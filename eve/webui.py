"""EVE desktop interface: a clean, simple chat.

ChatGPT-simple on purpose (v0.31): one main conversation, a history
sidebar, a small optional tools menu, and a simple settings panel.
Internal machinery names stay out of the main UI. Everything shown
is wired to the real backend or labelled honestly:

* chat ......... POST /api/chat {text, conversation_id} -> runtime
* history ...... GET /api/history?conversation_id=... (persisted
                 conversation context) + a local copy in the browser
* tools ........ POST /api/tool, GET /api/selfcheck (unchanged)
* model setup .. /api/model-setup/* with approval gate (unchanged);
                 first run with no local model shows a banner with
                 the frank download size, an approve button wired
                 to those same endpoints, and a dismiss that is
                 persisted in localStorage
* status ....... GET /api/status (unchanged shape)
* voice ........ browser speech recognition when the window really
                 provides it; otherwise an honest notice (Win+H on
                 Windows). There is no voice transcription endpoint.
* attachments .. text files are read in the browser and their text is
                 sent inside the chat message; images/other files are
                 previewed and sent as name/type/size metadata only,
                 labelled as such (EVE cannot see image content yet).

Stdlib HTTP server, no dependencies, no CDN, everything local.
"""

from __future__ import annotations

import json
import re
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from eve import __version__
from eve.build_info import build_info, version_string
from eve.model_setup import ModelSetup
from eve.orchestrator import TOOLS, ollama_status, run_tool, self_check
from eve.runtime import ColonyRuntime as Runtime

_CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _host_is_local(host_header: str) -> bool:
    """Exact localhost Host check (DNS-rebinding defense).

    A prefix check would accept ``127.0.0.1.evil.example`` — a public
    name that resolves to 127.0.0.1 — so the hostname is parsed and
    compared exactly, port stripped.
    """
    host = (host_header or "").strip().lower()
    if host.startswith("["):
        host = host[1:].split("]", 1)[0]
    else:
        host = host.split(":", 1)[0]
    return host in _LOCAL_HOSTS


def _origin_is_local(origin: str) -> bool:
    """Exact localhost Origin check; absent Origin is allowed (some
    same-origin GETs omit it), a present foreign one is not."""
    if not origin:
        return True
    parsed = urlparse(origin)
    return (parsed.scheme in ("http", "https")
            and (parsed.hostname or "").lower() in _LOCAL_HOSTS)

PAGE = r"""<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>EVE — مساعد حسين</title><style>
:root{
 --bg:#f7f7f5;--panel:#fff;--sidebar:#17191c;--sidebar2:#22262b;
 --line:#e5e2da;--line-dark:#ffffff1f;--text:#1c1e20;--muted:#6b7280;
 --muted-dark:#a7adb5;--accent:#b7791f;--accent-soft:#f5e8cf;
 --user-bubble:#efede8;--ok:#2e9e5b;--warn:#b7791f;--err:#c0392b;
 --radius:16px;--font:"Segoe UI",system-ui,-apple-system,Tahoma,Arial,sans-serif}
*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;font-family:var(--font);color:var(--text);background:var(--bg);
 display:flex;height:100dvh;overflow:hidden}
:focus-visible{outline:3px solid var(--accent);outline-offset:2px;border-radius:8px}
button{font-family:inherit;cursor:pointer}
button[disabled]{opacity:.5;cursor:default}
[hidden]{display:none!important}

/* ---------- sidebar: history ---------- */
aside{width:280px;flex:none;background:var(--sidebar);color:#f2f3f4;
 display:flex;flex-direction:column;padding:16px 12px;gap:10px;z-index:30}
.brand{display:flex;align-items:center;gap:10px;padding:2px 8px}
.avatar{width:34px;height:34px;flex:none;border-radius:50%;display:flex;
 align-items:center;justify-content:center;font-weight:800;font-size:12px;
 letter-spacing:.5px;color:#2a1c05;
 background:radial-gradient(circle at 35% 30%,#ffd9a0,#e0a458)}
.brand b{font-size:17px}
.brand .sub{color:var(--muted-dark);font-size:11.5px}
#new-chat{display:flex;align-items:center;gap:9px;width:100%;text-align:start;
 background:transparent;color:#f2f3f4;border:1px solid var(--line-dark);
 border-radius:12px;padding:11px 13px;font-size:14.5px;font-weight:700}
#new-chat:hover{background:var(--sidebar2)}
#history-search{width:100%;background:var(--sidebar2);color:#f2f3f4;
 border:1px solid var(--line-dark);border-radius:12px;padding:9px 13px;
 font-size:13.5px;font-family:inherit}
#history-search::placeholder{color:var(--muted-dark)}
.side-label{color:var(--muted-dark);font-size:11.5px;padding:6px 8px 0}
#history{flex:1;overflow-y:auto;display:flex;flex-direction:column;gap:2px}
.hist-item{display:flex;align-items:center;gap:4px;border-radius:10px;
 padding:2px 4px 2px 2px}
.hist-item:hover,.hist-item.active{background:var(--sidebar2)}
.hist-open{flex:1;min-width:0;background:none;border:0;color:#e8eaec;
 text-align:start;padding:8px;font-size:13.5px;line-height:1.5;
 white-space:nowrap;overflow:hidden;text-overflow:ellipsis;border-radius:8px}
.hist-del{flex:none;background:none;border:0;color:var(--muted-dark);
 width:28px;height:28px;border-radius:8px;font-size:15px;line-height:1}
.hist-del:hover{color:#ffb3a7;background:#ffffff14}
.hist-empty{color:var(--muted-dark);font-size:13px;line-height:1.9;padding:8px}
.side-foot{border-top:1px solid var(--line-dark);padding-top:10px;
 display:flex;flex-direction:column;gap:8px}
#memory-indicator{color:var(--muted-dark);font-size:12px;line-height:1.8;
 padding:0 8px}
#memory-indicator b{color:#e8eaec}
.side-btn{display:flex;align-items:center;gap:9px;width:100%;text-align:start;
 background:none;border:0;color:#e8eaec;border-radius:10px;
 padding:9px 10px;font-size:14px}
.side-btn:hover{background:var(--sidebar2)}
.side-btn svg,#new-chat svg{width:17px;height:17px;flex:none}
#scrim{position:fixed;inset:0;background:#0008;z-index:25}

/* ---------- main column ---------- */
main{flex:1;display:flex;flex-direction:column;min-width:0}
.topbar{display:flex;align-items:center;gap:10px;padding:10px 18px;
 border-bottom:1px solid var(--line);background:var(--bg)}
#menu-btn{display:none;background:none;border:0;width:40px;height:40px;
 border-radius:10px;color:var(--text)}
#menu-btn svg{width:21px;height:21px}
.top-title{min-width:0}
.top-title b{font-size:16px}
#status-line{color:var(--muted);font-size:12px;display:flex;align-items:center;gap:6px}
#status-dot{width:8px;height:8px;border-radius:50%;background:var(--warn);flex:none}
#status-dot.ok{background:var(--ok)}#status-dot.err{background:var(--err)}
.top-actions{margin-inline-start:auto;display:flex;gap:8px}
.top-btn{display:inline-flex;align-items:center;gap:7px;background:var(--panel);
 border:1px solid var(--line);border-radius:999px;padding:8px 15px;
 font-size:13.5px;font-weight:700;color:var(--text)}
.top-btn:hover{border-color:var(--accent)}
.top-btn svg{width:16px;height:16px}
#retry{background:var(--accent-soft);border:1px solid var(--accent);
 color:#6b4a08;border-radius:999px;padding:7px 14px;font-size:13px;font-weight:700}
#model-banner{display:flex;gap:12px;align-items:center;flex-wrap:wrap;
 background:#fdf6e3;border-bottom:1px solid #e3c98a;color:#5c430a;
 padding:11px 18px;font-size:13.5px;line-height:1.85}
#model-banner-text{flex:1;min-width:min(320px,100%)}
#model-banner-approve{background:#1c1e20;color:#fff;border:0;
 border-radius:999px;padding:9px 18px;font-size:13.5px;font-weight:800}
#model-banner-dismiss{background:none;border:1px solid #c9a94e;
 color:#5c430a;border-radius:999px;padding:8px 15px;
 font-size:13px;font-weight:700}

#chat-scroll{flex:1;overflow-y:auto;scroll-behavior:smooth}
#chat{max-width:760px;margin:0 auto;padding:28px 20px 12px;
 display:flex;flex-direction:column;gap:22px}
#empty{text-align:center;padding:9vh 10px 0}
#empty .avatar{width:56px;height:56px;font-size:17px;margin:0 auto 16px}
#empty h2{font-size:25px;margin:0 0 8px;font-weight:700}
#empty p{color:var(--muted);margin:0 auto 24px;line-height:1.9;max-width:460px}
.chips{display:flex;flex-wrap:wrap;gap:9px;justify-content:center}
.chip{background:var(--panel);border:1px solid var(--line);border-radius:999px;
 padding:10px 17px;font-size:14px;color:var(--text)}
.chip:hover{border-color:var(--accent)}
.msg{line-height:1.95;font-size:15.5px;white-space:pre-wrap;word-break:break-word}
.msg.me{align-self:flex-start;background:var(--user-bubble);
 border-radius:20px;border-start-start-radius:6px;padding:11px 17px;
 max-width:82%}
.msg.eve{align-self:stretch;padding:0 2px}
.msg .who{display:block;font-size:11.5px;font-weight:800;color:var(--accent);
 margin-bottom:3px;letter-spacing:.3px}
.msg .files{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.msg .file-tag{background:#fff;border:1px solid var(--line);border-radius:999px;
 padding:3px 11px;font-size:12px;color:var(--muted)}
.msg.approval-card{background:#fdf6e3;border:1.5px solid var(--warn);
 border-radius:var(--radius);padding:15px 18px}
.approval-badge{display:inline-block;background:var(--warn);color:#fff;
 font-size:12px;font-weight:800;border-radius:999px;padding:2px 12px;margin-bottom:7px}
.approval-hint{display:block;margin-top:9px;padding-top:9px;
 border-top:1px dashed #b7791f66;color:#6b4a08;font-size:13px}
#progress{max-width:760px;margin:0 auto;padding:0 22px 8px;color:var(--muted);
 font-size:14px;display:flex;align-items:center;gap:10px;width:100%}
.dots{display:inline-flex;gap:5px}
.dots i{width:8px;height:8px;border-radius:50%;background:var(--accent);
 animation:bounce 1.1s ease-in-out infinite}
.dots i:nth-child(2){animation-delay:.15s}.dots i:nth-child(3){animation-delay:.3s}
@keyframes bounce{30%{transform:translateY(-6px)}60%{transform:none;opacity:.45}}

/* ---------- composer ---------- */
.composer-wrap{padding:6px 20px 14px}
.composer-inner{max-width:760px;margin:0 auto}
#notice{display:flex;gap:10px;align-items:flex-start;background:#fdf6e3;
 border:1px solid #e3c98a;border-radius:12px;padding:10px 14px;
 font-size:13.5px;line-height:1.8;color:#5c430a;margin-bottom:10px}
#notice button{background:none;border:0;font-size:16px;color:#5c430a;flex:none}
#attachments{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:10px}
.att{display:flex;align-items:center;gap:9px;background:var(--panel);
 border:1px solid var(--line);border-radius:12px;padding:7px 11px;max-width:100%}
.att img{width:40px;height:40px;object-fit:cover;border-radius:8px;flex:none}
.att .att-icon{width:40px;height:40px;flex:none;border-radius:8px;
 background:var(--accent-soft);display:flex;align-items:center;
 justify-content:center;color:var(--accent)}
.att .att-icon svg{width:19px;height:19px}
.att .att-name{font-size:13px;font-weight:700;max-width:210px;
 white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.att .att-note{font-size:11.5px;color:var(--muted);line-height:1.6}
.att .att-del{background:none;border:0;color:var(--muted);font-size:16px;flex:none}
.composer{display:flex;align-items:flex-end;gap:6px;background:var(--panel);
 border:1px solid var(--line);border-radius:26px;padding:7px 9px;
 box-shadow:0 6px 24px #00000012}
.composer:focus-within{border-color:#c9c2b2}
.composer textarea{flex:1;resize:none;border:0;outline:none;background:none;
 padding:9px 8px;font-size:16px;font-family:inherit;line-height:1.65;
 max-height:150px;color:var(--text)}
.icon-btn{flex:none;width:40px;height:40px;border-radius:50%;border:0;
 background:none;color:var(--muted);display:flex;align-items:center;
 justify-content:center}
.icon-btn:hover{background:var(--user-bubble);color:var(--text)}
.icon-btn svg{width:20px;height:20px}
#mic-btn.listening{background:#fde8e4;color:var(--err);
 animation:pulse 1.2s ease-in-out infinite}
@keyframes pulse{50%{box-shadow:0 0 0 7px #c0392b22}}
#send{flex:none;width:40px;height:40px;border-radius:50%;border:0;
 background:#1c1e20;color:#fff;display:flex;align-items:center;justify-content:center}
#send svg{width:18px;height:18px}
#send[disabled]{background:#d8d5cd;cursor:default}
.composer-hint{text-align:center;color:var(--muted);font-size:11.5px;
 margin-top:9px;line-height:1.7}

/* ---------- tools menu + settings ---------- */
#tools-menu{position:absolute;top:58px;inset-inline-end:18px;z-index:40;
 width:min(340px,calc(100vw - 32px));max-height:min(70dvh,560px);overflow-y:auto;
 background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);
 box-shadow:0 18px 44px #0003;padding:10px}
#tools-menu h3{margin:6px 10px 4px;font-size:14px}
#tools-menu .menu-note{color:var(--muted);font-size:12.5px;line-height:1.8;
 margin:0 10px 8px}
.tool{display:flex;align-items:center;justify-content:space-between;gap:10px;
 width:100%;text-align:start;background:none;border:0;border-radius:10px;
 padding:10px 11px;font-size:14px;color:var(--text)}
.tool:hover{background:var(--bg)}
.tool .go{color:var(--muted);font-size:12px;flex:none}
#settings-overlay{position:fixed;inset:0;background:#0007;z-index:50;
 display:flex;align-items:center;justify-content:center;padding:18px}
#settings{width:min(520px,100%);max-height:88dvh;overflow-y:auto;
 background:var(--panel);border-radius:20px;padding:24px;
 box-shadow:0 24px 60px #0005}
#settings h2{margin:0 0 4px;font-size:19px}
#settings .set-sub{color:var(--muted);font-size:13px;margin:0 0 16px;line-height:1.8}
.set-row{display:flex;align-items:center;justify-content:space-between;gap:14px;
 padding:13px 0;border-top:1px solid var(--line)}
.set-row .set-label{font-size:14.5px;font-weight:700}
.set-row .set-note{color:var(--muted);font-size:12.5px;line-height:1.75;margin-top:2px}
.set-btn{flex:none;background:var(--panel);border:1px solid var(--line);
 border-radius:999px;padding:9px 16px;font-size:13.5px;font-weight:700;color:var(--text)}
.set-btn:hover{border-color:var(--accent)}
.set-btn.danger{color:var(--err)}
.switch{position:relative;width:48px;height:27px;flex:none}
.switch input{opacity:0;width:100%;height:100%;margin:0;cursor:pointer;
 position:absolute;inset:0;z-index:2}
.switch i{position:absolute;inset:0;background:#d8d5cd;border-radius:999px;
 transition:background .15s}
.switch i::after{content:"";position:absolute;top:3px;inset-inline-start:3px;
 width:21px;height:21px;border-radius:50%;background:#fff;transition:transform .15s}
.switch input:checked + i{background:var(--ok)}
.switch input:checked + i::after{transform:translateX(-21px)}
.switch input[disabled]{cursor:default}
#modelsetup-status{color:var(--muted);font-size:13px;line-height:1.85}
.setupbar{height:8px;background:var(--user-bubble);border-radius:999px;
 overflow:hidden;margin-top:8px}
.setupbar i{display:block;height:100%;width:0;background:var(--accent);
 border-radius:999px;transition:width .4s}
#modelsetup-cancel{margin-top:8px;background:none;color:var(--err);
 border:1px solid #e5b3ab;border-radius:999px;padding:7px 15px;
 font-size:13px;font-weight:700}
#settings-close{margin-top:18px;width:100%;background:#1c1e20;color:#fff;
 border:0;border-radius:999px;padding:13px;font-size:15px;font-weight:800}

@media(max-width:860px){
 aside{position:fixed;inset-block:0;inset-inline-start:0;width:min(300px,86vw);
  transform:translateX(105%);transition:transform .25s;
  box-shadow:0 0 44px #0006}
 aside.open{transform:none}
 #menu-btn{display:flex;align-items:center;justify-content:center}
 .msg.me{max-width:92%}
 #chat{padding:20px 14px 10px}
 .composer-wrap{padding:6px 12px 12px}
 .top-btn .top-btn-text{display:none}
 .top-btn{padding:9px 12px}}
@media(prefers-reduced-motion:reduce){
 .dots i,#mic-btn.listening{animation:none}
 #chat-scroll{scroll-behavior:auto}
 aside,.setupbar i,.switch i,.switch i::after{transition:none}}
</style></head><body>

<aside id="sidebar" aria-label="سجل المحادثات">
 <div class="brand"><div class="avatar" aria-hidden="true">EVE</div>
  <div><b>EVE</b><div class="sub">مساعد حسين • على جهازك بس</div></div></div>
 <button id="new-chat" type="button">
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/></svg>
  محادثة جديدة</button>
 <input id="history-search" type="search" aria-label="دور في المحادثات"
  placeholder="دور في محادثاتك…">
 <div class="side-label">المحادثات</div>
 <nav id="history" aria-label="محادثات سابقة"></nav>
 <div class="side-foot">
  <div id="memory-indicator" role="status" aria-live="polite">
   الذاكرة والسياق: <b>لسه ما وصلش عدد الأحداث المحفوظة</b></div>
  <button class="side-btn" id="settings-btn" type="button">
   <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="3.2"/><path d="M19 12a7 7 0 0 0-.1-1.2l2-1.5-2-3.4-2.3 1a7 7 0 0 0-2-1.2L14.2 3h-4l-.4 2.7a7 7 0 0 0-2 1.2l-2.3-1-2 3.4 2 1.5A7 7 0 0 0 5 12c0 .4 0 .8.1 1.2l-2 1.5 2 3.4 2.3-1a7 7 0 0 0 2 1.2l.4 2.7h4l.4-2.7a7 7 0 0 0 2-1.2l2.3 1 2-3.4-2-1.5c.1-.4.1-.8.1-1.2z"/></svg>
   الإعدادات</button>
 </div>
</aside>
<div id="scrim" hidden></div>

<main>
 <header class="topbar">
  <button id="menu-btn" type="button" aria-label="افتح سجل المحادثات"
   aria-expanded="false" aria-controls="sidebar">
   <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h16"/></svg>
  </button>
  <div class="top-title"><b>EVE</b>
   <div id="status-line" role="status" aria-live="polite">
    <span id="status-dot" aria-hidden="true"></span>
    <span id="status-text">بتصل بـEVE…</span></div></div>
  <div class="top-actions">
   <button id="retry" type="button" hidden>حاولي تاني</button>
   <button class="top-btn" id="tools-btn" type="button"
    aria-haspopup="true" aria-expanded="false" aria-controls="tools-menu">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14.5 6.5a4 4 0 0 1 5.3-3.8L16.5 6l3.5 3.5 3.3-3.3a4 4 0 0 1-5.3 5.3L8.6 21a2.1 2.1 0 0 1-3-3l9.4-9.4a4 4 0 0 1-.5-2.1z"/></svg>
    <span class="top-btn-text">الأدوات</span></button>
  </div>
 </header>

 <section id="model-banner" role="status" aria-live="polite" hidden>
  <div id="model-banner-text"></div>
  <button id="model-banner-approve" type="button">موافق، ثبتي النموذج المحلي</button>
  <button id="model-banner-dismiss" type="button">مش دلوقتي</button>
 </section>

 <div id="tools-menu" role="menu" aria-label="أدوات EVE" hidden>
  <h3>الأدوات</h3>
  <p class="menu-note">اختياري — تقدر تطلب أي حاجة بالكلام في الشات.
   كل أداة هنا بتشتغل بجد على جهازك ونتيجتها بتظهر في المحادثة.</p>
  <div id="tools"></div>
 </div>

 <div id="chat-scroll">
  <div id="chat" role="log" aria-live="polite" aria-label="المحادثة مع EVE">
   <section id="empty">
    <div class="avatar" aria-hidden="true">EVE</div>
    <h2>أهلًا يا حسين، أنا EVE</h2>
    <p>كلمني بالمصري زي ما بتتكلم. أقدر أفتكر، أخطط، أكتب، أحسب،
     وأشغل أدواتي من هنا — وكل حاجة على جهازك.</p>
    <div class="chips">
     <button class="chip" type="button" data-prompt="ايه مهامي؟">ايه مهامي؟</button>
     <button class="chip" type="button" data-prompt="اعملي خطة لهدفي">اعملي خطة لهدفي</button>
     <button class="chip" type="button" data-prompt="فكرني اشتري كشكول بكرة">فكرني اشتري كشكول بكرة</button>
     <button class="chip" type="button" data-prompt="طقس القاهرة">طقس القاهرة</button>
     <button class="chip" type="button" data-prompt="الدولار بكام">الدولار بكام</button>
    </div>
   </section>
  </div>
  <div id="progress" role="status" aria-live="polite" hidden>
   <span class="dots" aria-hidden="true"><i></i><i></i><i></i></span>
   <span id="progress-text">EVE بتفكر…</span></div>
 </div>

 <div class="composer-wrap"><div class="composer-inner">
  <div id="notice" role="status" aria-live="polite" hidden>
   <span id="notice-text"></span>
   <button id="notice-close" type="button" aria-label="اقفل التنبيه">×</button>
  </div>
  <div id="attachments" aria-label="المرفقات"></div>
  <div class="composer">
   <button class="icon-btn" id="attach-btn" type="button"
    aria-label="ارفق ملف أو صورة">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>
   </button>
   <input id="attach-input" type="file" multiple hidden
    accept="image/*,.txt,.md,.csv,.json,.log,.py,.js,.ts,.html,.css,.xml,.yml,.yaml,.ini,.cfg,.sh,.bat">
   <textarea id="in" rows="1" aria-label="اكتب رسالتك لـEVE"
    placeholder="كلم EVE بالمصري…"></textarea>
   <button class="icon-btn" id="mic-btn" type="button"
    aria-label="اتكلم بدل ما تكتب" aria-pressed="false">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>
   </button>
   <button id="send" type="button" aria-label="ابعت الرسالة لـEVE" disabled>
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 19V5M6 11l6-6 6 6"/></svg>
   </button>
  </div>
  <div class="composer-hint">Enter للإرسال • Shift+Enter لسطر جديد •
   EVE ممكن تغلط، راجع الحاجات المهمة</div>
 </div></div>
</main>

<div id="settings-overlay" hidden>
 <section id="settings" role="dialog" aria-modal="true" aria-label="إعدادات EVE">
  <h2>الإعدادات</h2>
  <p class="set-sub" id="settings-version">نسخة __EVE_VERSION__ • كل حاجة على جهازك، ميزانية صفر</p>

  <div class="set-row"><div>
    <div class="set-label">النموذج المحلي</div>
    <div class="set-note" id="model-note">حالة النموذج المحلي هتظهر هنا أول ما EVE ترد على فحص الحالة.</div></div>
   <button class="set-btn" id="modelsetup" type="button">ثبتي النموذج المحلي</button>
  </div>
  <div id="modelsetup-status" role="status" aria-live="polite"></div>
  <div class="setupbar" id="setupbar" hidden role="progressbar"
   aria-label="تقدم إعداد النموذج" aria-valuemin="0" aria-valuemax="100">
   <i id="setupbar-fill"></i></div>
  <button id="modelsetup-cancel" type="button" hidden>إلغاء الإعداد</button>

  <div class="set-row"><div>
    <div class="set-label">فحص الأدوات</div>
    <div class="set-note" id="tools-note">بيجرب كل أداة ويقولك لو فيه حاجة عطلانة</div></div>
   <button class="set-btn" id="selfcheck" type="button">افحصي كل الأدوات</button>
  </div>

  <div class="set-row"><div>
    <div class="set-label">اقرأي الردود بصوت</div>
    <div class="set-note" id="speak-note">بصوت الجهاز نفسه، لو متاح</div></div>
   <label class="switch"><input type="checkbox" id="speak-toggle"
     aria-label="اقرأي الردود بصوت"><i aria-hidden="true"></i></label>
  </div>

  <div class="set-row"><div>
    <div class="set-label">الصوت والإملاء</div>
    <div class="set-note" id="voice-note">حالة الصوت هتظهر هنا أول ما EVE ترد على فحص الحالة.</div></div>
  </div>

  <div class="set-row"><div>
    <div class="set-label">الذاكرة والسياق</div>
    <div class="set-note" id="memory-note">عدد الأحداث المحفوظة هيظهر هنا أول ما EVE ترد على فحص الحالة.</div></div>
  </div>

  <div class="set-row"><div>
    <div class="set-label">مسح سجل المحادثات من النافذة دي</div>
    <div class="set-note">بيمسح النسخة المعروضة هنا بس.
     ذاكرة EVE المحفوظة على جهازك مش بتتمسح من هنا.</div></div>
   <button class="set-btn danger" id="clear-history" type="button">امسحي السجل</button>
  </div>

  <button id="settings-close" type="button">تمام</button>
 </section>
</div>

<script>
"use strict";
const $=id=>document.getElementById(id);
const chatEl=$("chat"),scrollEl=$("chat-scroll"),emptyEl=$("empty"),
 progress=$("progress"),progressText=$("progress-text"),
 sendBtn=$("send"),input=$("in"),micBtn=$("mic-btn");
let busy=false,attachments=[],statusInfo=null;
const CONN_ERR="حصلت مشكلة في الاتصال المحلي. اقفل وافتح EVE تاني.";
/* Status resilience: one slow/failed /api/status must never claim EVE
   is unreachable while chat works. loadStatus retries with a timeout,
   and the "مش قادرة أوصل" banner appears only after repeated failed
   rounds with no successful local contact in between. Any HTTP reply
   (chat, tool, status) counts as contact and resets the counter. */
let statusFailures=0,lastContactOk=0,statusLiveOk=false,
 statusInFlight=null,
 statusRetryTimer=null,connNoticeShown=false;
const STATUS_CACHE_KEY="eve_last_status_v1";
const STATUS_TIMEOUT_MS=5000,STATUS_ATTEMPTS=3,STATUS_BANNER_AFTER=3;
function markContactOk(){lastContactOk=Date.now();statusFailures=0;
 if(connNoticeShown){connNoticeShown=false;$("notice").hidden=true}}
async function fetchJSONWithTimeout(url,ms){
 const ctl=(typeof AbortController!=="undefined")?
  new AbortController():null;
 const timer=ctl?setTimeout(()=>ctl.abort(),ms):null;
 try{const r=await fetch(url,ctl?{signal:ctl.signal}:undefined);
  if(!r.ok)throw new Error("HTTP "+r.status);
  markContactOk();
  return await r.json()}
 finally{if(timer)clearTimeout(timer)}}

/* ---------- conversations: local copy + backend context ---------- */
const LS_KEY="eve_ui_conversations_v1";
let store={active:"desktop",conversations:[]};
try{const raw=JSON.parse(localStorage.getItem(LS_KEY)||"null");
 if(raw&&Array.isArray(raw.conversations))store=raw}catch(e){}
function saveStore(){
 store.conversations=store.conversations.slice(0,30);
 store.conversations.forEach(c=>{c.messages=c.messages.slice(-200)});
 try{localStorage.setItem(LS_KEY,JSON.stringify(store))}catch(e){}}
function activeConv(){
 let c=store.conversations.find(x=>x.id===store.active);
 if(!c){c={id:store.active||"desktop",title:"محادثة جديدة",
  updated:Date.now(),messages:[]};
  store.conversations.unshift(c);saveStore()}
 return c}
function newConversation(){
 const id="chat-"+Date.now().toString(36);
 store.conversations.unshift({id:id,title:"محادثة جديدة",
  updated:Date.now(),messages:[]});
 store.active=id;saveStore();renderHistory();renderChat();
 toggleSidebar(false);input.focus()}
function switchConversation(id){
 if(busy)return;
 store.active=id;saveStore();renderHistory();renderChat();
 toggleSidebar(false);input.focus()}
function deleteConversation(id){
 store.conversations=store.conversations.filter(c=>c.id!==id);
 if(store.active===id){
  store.active=store.conversations.length?store.conversations[0].id:"desktop"}
 saveStore();renderHistory();renderChat()}
function renderHistory(){
 const q=($("history-search").value||"").trim();
 const box=$("history");box.textContent="";
 const list=store.conversations.filter(c=>
  !q||(c.title||"").includes(q)||
  c.messages.some(m=>m.text.includes(q)));
 if(!list.length){const d=document.createElement("div");
  d.className="hist-empty";
  d.textContent=q?"مفيش محادثة فيها الكلمة دي.":
   "لسه مفيش محادثات. ابدأ كلامك وهتظهر هنا.";
  box.appendChild(d);return}
 list.forEach(c=>{
  const row=document.createElement("div");
  row.className="hist-item"+(c.id===store.active?" active":"");
  const open=document.createElement("button");open.type="button";
  open.className="hist-open";open.textContent=c.title||"محادثة";
  open.title=c.title||"محادثة";
  open.addEventListener("click",()=>switchConversation(c.id));
  const del=document.createElement("button");del.type="button";
  del.className="hist-del";del.textContent="×";
  del.setAttribute("aria-label","امسح المحادثة دي من السجل");
  del.title="مسح من سجل النافذة دي بس";
  del.addEventListener("click",()=>deleteConversation(c.id));
  row.appendChild(open);row.appendChild(del);box.appendChild(row)})}
$("history-search").addEventListener("input",renderHistory);
$("new-chat").addEventListener("click",newConversation);

/* ---------- chat rendering (textContent only) ---------- */
const APPROVAL=/(محتاجة موافقتك|موافقتك الصريحة|من غير موافقتك|توافق قبل|موافق\s*؟)/;
function displayText(t){
 return String(t)
  .replace(/\[مرفق نصي:[^\]]*\][\s\S]*?\[\/مرفق نصي\]/g,
   m=>"[ملف مرفق: "+(m.match(/\[مرفق نصي:\s*([^\](]+)/)||[])[1]+"]")
  .replace(/\[صورة مرفقة:[^\]]*\]/g,
   m=>"[صورة مرفقة: "+(m.match(/\[صورة مرفقة:\s*([^,\]]+)/)||[])[1]+"]")
  .replace(/\[ملف مرفق:[^\]]*\]/g,
   m=>"[ملف مرفق: "+(m.match(/\[ملف مرفق:\s*([^,\]]+)/)||[])[1]+"]")}
function bubble(text,me,files){
 const d=document.createElement("div");
 const approval=!me&&APPROVAL.test(text);
 d.className="msg "+(me?"me":approval?"approval-card":"eve");
 if(approval){const b=document.createElement("span");
  b.className="approval-badge";b.textContent="محتاجة موافقتك";
  d.appendChild(b);d.appendChild(document.createElement("br"))}
 if(!me){const who=document.createElement("span");who.className="who";
  who.textContent="EVE";d.appendChild(who)}
 d.appendChild(document.createTextNode(displayText(text)));
 if(files&&files.length){const f=document.createElement("div");
  f.className="files";
  files.forEach(name=>{const s=document.createElement("span");
   s.className="file-tag";s.textContent=name;f.appendChild(s)});
  d.appendChild(f)}
 if(approval){const h=document.createElement("span");
  h.className="approval-hint";
  h.textContent="الموافقة أو الرفض بيتموا هنا في الشات — رد عليّا قبل ما أنفذ.";
  d.appendChild(h)}
 return d}
function scrollDown(){scrollEl.scrollTop=scrollEl.scrollHeight}
function renderChat(){
 const c=activeConv();
 chatEl.textContent="";
 if(!c.messages.length){chatEl.appendChild(emptyEl)}
 else c.messages.forEach(m=>
  chatEl.appendChild(bubble(m.text,m.role==="me",m.files)));
 updateMemoryIndicator();scrollDown()}
function add(text,me,files){
 const c=activeConv();
 if(!c.messages.length)chatEl.textContent="";
 chatEl.appendChild(bubble(text,me,files));
 c.messages.push({role:me?"me":"eve",text:text,files:files||[]});
 if(me&&c.messages.filter(m=>m.role==="me").length===1)
  c.title=displayText(text).slice(0,48)||"محادثة";
 c.updated=Date.now();
 store.conversations.sort((a,b)=>b.updated-a.updated);
 saveStore();renderHistory();updateMemoryIndicator();scrollDown()}
function setBusy(on,label){
 busy=on;progress.hidden=!on;
 chatEl.setAttribute("aria-busy",on?"true":"false");
 if(on){progressText.textContent=label||"EVE بتفكر…";scrollDown()}
 updateSend()}
function showNotice(text){$("notice-text").textContent=text;
 $("notice").hidden=false}
$("notice-close").addEventListener("click",()=>{$("notice").hidden=true});

/* ---------- speaking replies (device voice, honest if absent) ---------- */
const canSpeak="speechSynthesis" in window;
const speakToggle=$("speak-toggle");
try{speakToggle.checked=localStorage.getItem("eve_speak")==="1"}catch(e){}
if(!canSpeak){speakToggle.disabled=true;speakToggle.checked=false;
 $("speak-note").textContent="قراءة الردود بصوت مش متاحة في النافذة دي."}
speakToggle.addEventListener("change",()=>{
 try{localStorage.setItem("eve_speak",speakToggle.checked?"1":"0")}catch(e){}
 if(!speakToggle.checked&&canSpeak)speechSynthesis.cancel()});
function speakReply(text){
 if(!canSpeak||!speakToggle.checked)return;
 try{speechSynthesis.cancel();
  const u=new SpeechSynthesisUtterance(displayText(text).slice(0,600));
  u.lang="ar-EG";
  const v=speechSynthesis.getVoices().find(v=>v.lang&&v.lang.startsWith("ar"));
  if(v)u.voice=v;
  speechSynthesis.speak(u)}catch(e){}}

/* ---------- attachments ---------- */
const TEXT_EXT=/\.(txt|md|csv|json|log|py|js|ts|html|css|xml|ya?ml|ini|cfg|sh|bat)$/i;
function fmtSize(n){if(n<1024)return n+" بايت";
 if(n<1048576)return Math.round(n/102.4)/10+" كيلوبايت";
 return Math.round(n/104857.6)/10+" ميجابايت"}
function renderAttachments(){
 const box=$("attachments");box.textContent="";
 attachments.forEach((a,i)=>{
  const d=document.createElement("div");d.className="att";
  if(a.kind==="image"&&a.url){const img=document.createElement("img");
   img.src=a.url;img.alt="";d.appendChild(img)}
  else{const ic=document.createElement("div");ic.className="att-icon";
   ic.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/></svg>';
   d.appendChild(ic)}
  const meta=document.createElement("div");
  const name=document.createElement("div");name.className="att-name";
  name.textContent=a.name;name.title=a.name;meta.appendChild(name);
  const note=document.createElement("div");note.className="att-note";
  note.textContent=fmtSize(a.size)+" • "+(
   a.kind==="text"?"هيتبعت نصه مع رسالتك":
   a.kind==="image"?"معاينة هنا، وهيوصل اسمها وحجمها بس — EVE لسه مش بتشوف محتوى الصور":
   "هيوصل اسمه وحجمه بس، مش محتواه");
  meta.appendChild(note);d.appendChild(meta);
  const del=document.createElement("button");del.type="button";
  del.className="att-del";del.textContent="×";
  del.setAttribute("aria-label","شيل المرفق "+a.name);
  del.addEventListener("click",()=>{
   if(a.url)URL.revokeObjectURL(a.url);
   attachments.splice(i,1);renderAttachments();updateSend()});
  d.appendChild(del);box.appendChild(d)})}
async function addFiles(fileList){
 const files=Array.from(fileList||[]);
 for(const f of files){
  if(attachments.length>=4){
   showNotice("آخرك ٤ مرفقات في الرسالة الواحدة.");break}
  const isImage=f.type.startsWith("image/");
  const isText=!isImage&&(f.type.startsWith("text/")||TEXT_EXT.test(f.name));
  const att={name:f.name,size:f.size,type:f.type||"غير معروف",
   kind:isImage?"image":isText?"text":"file",text:"",url:""};
  if(isImage)att.url=URL.createObjectURL(f);
  if(isText){try{att.text=await f.text()}catch(e){
   att.kind="file";
   showNotice("ما قدرتش أقرأ «"+f.name+"»، هيوصل اسمه وحجمه بس.")}}
  attachments.push(att)}
 renderAttachments();updateSend();input.focus()}
$("attach-btn").addEventListener("click",()=>$("attach-input").click());
$("attach-input").addEventListener("change",e=>{
 addFiles(e.target.files);e.target.value=""});
input.addEventListener("paste",e=>{
 const files=e.clipboardData&&e.clipboardData.files;
 if(files&&files.length){e.preventDefault();addFiles(files)}});
function composeMessage(text){
 let out=text||(attachments.length?"شوفي المرفق ده وقوليلي رأيك":"");
 let budget=20000-out.length;
 attachments.forEach(a=>{
  if(a.kind==="text"&&a.text){
   const excerpt=a.text.slice(0,Math.max(0,Math.min(10000,budget)));
   budget-=excerpt.length;
   out+="\n\n[مرفق نصي: "+a.name+" ("+fmtSize(a.size)+")]\n"+excerpt+
    (excerpt.length<a.text.length?
     "\n…(النص اتقص هنا عشان الرسالة ما تطولش زيادة)":"")+
    "\n[/مرفق نصي]"}
  else if(a.kind==="image"){
   out+="\n\n[صورة مرفقة: "+a.name+", "+a.type+", "+fmtSize(a.size)+
    " — ملحوظة: EVE لسه مش بتشوف محتوى الصور، وصلها الاسم والحجم بس]"}
  else{
   out+="\n\n[ملف مرفق: "+a.name+", "+a.type+", "+fmtSize(a.size)+
    " — ملحوظة: وصل الاسم والحجم بس، مش محتوى الملف]"}});
 return out}

/* ---------- voice input: real browser dictation or honest notice ---------- */
const SR=window.SpeechRecognition||window.webkitSpeechRecognition;
let recog=null,listening=false;
function setListening(on){
 listening=on;micBtn.classList.toggle("listening",on);
 micBtn.setAttribute("aria-pressed",on?"true":"false");
 micBtn.setAttribute("aria-label",on?"وقف السمع":"اتكلم بدل ما تكتب");
 if(on)showNotice("بسمعك… اتكلم، وكلامك هيتكتب في مربع الرسالة. "+
  "راجعه وبعدين ابعته. ملحوظة: التعرف الصوتي بتاع المتصفح ممكن "+
  "يعالج صوتك بره الجهاز حسب المتصفح. دوس الميكروفون تاني للإيقاف.")}
micBtn.addEventListener("click",()=>{
 if(listening&&recog){recog.stop();return}
 if(!SR){
  showNotice("الإملاء الصوتي مش متاح في النافذة دي، ومفيش محرك تحويل "+
   "صوت لنص شغال هنا. على ويندوز جرّب Win+H وانت واقف في مربع "+
   "الكتابة، أو اكتب رسالتك.");
  input.focus();return}
 const base=input.value?input.value.replace(/\s+$/,"")+" ":"";
 recog=new SR();recog.lang="ar-EG";recog.interimResults=true;
 recog.continuous=false;
 recog.onresult=e=>{
  let heard="";
  for(let i=0;i<e.results.length;i++)heard+=e.results[i][0].transcript;
  input.value=base+heard;autoGrow();updateSend()};
 recog.onerror=e=>{
  setListening(false);
  showNotice(e.error==="not-allowed"||e.error==="service-not-allowed"?
   "الميكروفون مرفوض أو مش مسموح للنافذة دي. اسمح بيه من إعدادات "+
   "النظام/المتصفح، أو اكتب رسالتك.":
   "السمع وقف ("+e.error+"). جرّب تاني أو اكتب رسالتك.")};
 recog.onend=()=>{setListening(false);input.focus()};
 try{recog.start();setListening(true)}
 catch(e){showNotice("ما قدرتش أبدأ السمع. جرّب تاني أو اكتب.")}});

/* ---------- sending ---------- */
async function postJSON(url,body){
 const r=await fetch(url,{method:"POST",
  headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
 markContactOk();  /* a reply here means EVE is reachable, period */
 return r.json()}
async function ask(display,composed,files){
 add(display,true,files);setBusy(true);
 try{const j=await postJSON("/api/chat",
   {text:composed,conversation_id:store.active});
  add(j.reply,false);speakReply(j.reply)}
 catch(e){add(CONN_ERR,false)}
 finally{setBusy(false);input.focus();loadStatus()}}
function send(){
 const v=input.value.trim();
 if(busy||(!v&&!attachments.length))return;
 const files=attachments.map(a=>a.name);
 const composed=composeMessage(v);
 attachments.forEach(a=>{if(a.url)URL.revokeObjectURL(a.url)});
 attachments=[];renderAttachments();
 input.value="";autoGrow();updateSend();
 ask(v||"شوفي المرفق ده",composed,files)}
function updateSend(){
 sendBtn.disabled=busy||(!input.value.trim()&&!attachments.length)}
function autoGrow(){input.style.height="auto";
 input.style.height=Math.min(input.scrollHeight,150)+"px"}
sendBtn.addEventListener("click",send);
input.addEventListener("keydown",e=>{
 if(e.key==="Enter"&&!e.shiftKey){e.preventDefault();send()}});
input.addEventListener("input",()=>{autoGrow();updateSend()});
document.querySelectorAll(".chip").forEach(ch=>
 ch.addEventListener("click",()=>{
  if(!busy)ask(ch.dataset.prompt,ch.dataset.prompt,[])}));

/* ---------- tools menu (real tools, optional) ---------- */
function toggleTools(force){
 const m=$("tools-menu");
 const open=force!==undefined?force:m.hidden;
 m.hidden=!open;
 $("tools-btn").setAttribute("aria-expanded",open?"true":"false")}
$("tools-btn").addEventListener("click",e=>{
 e.stopPropagation();toggleTools()});
document.addEventListener("click",e=>{
 if(!$("tools-menu").hidden&&!$("tools-menu").contains(e.target))
  toggleTools(false)});
async function callTool(id,label){
 if(busy)return;
 toggleTools(false);
 add("شغلي: "+label,true);setBusy(true,"EVE بتشغل «"+label+"»…");
 try{const j=await postJSON("/api/tool",{tool:id});
  add(j.reply,false);speakReply(j.reply)}
 catch(e){add(CONN_ERR,false)}
 finally{setBusy(false);loadStatus()}}
function renderTools(list){
 const box=$("tools");box.textContent="";
 list.forEach(t=>{
  const b=document.createElement("button");b.type="button";
  b.className="tool";b.setAttribute("role","menuitem");
  b.setAttribute("aria-label","شغلي أداة "+t.label);
  const s=document.createElement("span");s.textContent=t.label;
  const go=document.createElement("span");go.className="go";
  go.textContent="تشغيل";
  b.appendChild(s);b.appendChild(go);
  b.addEventListener("click",()=>callTool(t.id,t.label));
  box.appendChild(b)})}
$("selfcheck").addEventListener("click",async()=>{
 if(busy)return;
 closeSettings();
 add("افحصي كل الأدوات",true);
 setBusy(true,"EVE بتفحص كل الأدوات واحدة واحدة…");
 try{const r=await fetch("/api/selfcheck");const j=await r.json();
  add(j.reply,false)}
 catch(e){add("الفحص ما وصلش. اقفل وافتح EVE تاني.",false)}
 finally{setBusy(false);loadStatus()}});

/* ---------- local model setup: real progress + real cancel ---------- */
let setupTimer=null;
function showSetup(st){
 const el=$("modelsetup-status"),bar=$("setupbar"),
  fill=$("setupbar-fill"),cancel=$("modelsetup-cancel");
 el.textContent=st.stage_text+
  (st.percent!=null&&st.running?" ("+Math.round(st.percent)+"%)":"");
 bar.hidden=!st.running;cancel.hidden=!st.running;
 if(st.running&&st.percent!=null){
  fill.style.width=Math.max(0,Math.min(100,st.percent))+"%";
  bar.setAttribute("aria-valuenow",String(Math.round(st.percent)))}}
async function pollSetup(){
 try{const r=await fetch("/api/model-setup/status");
  const j=await r.json();showSetup(j.setup);
  if(["done","error","cancelled"].includes(j.setup.state)){
   clearInterval(setupTimer);setupTimer=null;
   add(j.setup.stage_text,false);loadStatus()}}
 catch(e){clearInterval(setupTimer);setupTimer=null}}
$("modelsetup-cancel").addEventListener("click",async()=>{
 try{const j=await postJSON("/api/model-setup/cancel",{});
  add(j.reply,false);showSetup(j.setup)}
 catch(e){add(CONN_ERR,false)}});
async function startModelSetup(fromBanner){
 try{const r=await fetch("/api/model-setup/status?detect=1");
  const j=await r.json();
  if(j.detect&&j.detect.ready){
   $("model-banner").hidden=true;
   showNotice("النموذج المحلي "+j.plan.model+
    " موجود وشغال أصلًا، ما نزلتش حاجة.");loadStatus();return}
  if(j.setup.running){
   showNotice("الإعداد شغال أصلًا: "+j.setup.stage_text);
   showSetup(j.setup);
   if(!setupTimer)setupTimer=setInterval(pollSetup,2000);return}
  /* From the banner, the frank size was already on screen and the
     approve button IS the approval; from Settings, confirm first. */
  if(!fromBanner){
   const ok=confirm(j.plan.frank_text+"\n\nالخطوات:\n- "+
    j.plan.steps.join("\n- ")+"\n\nأوافق وأبدأ التنزيل؟");
   if(!ok){showNotice("تمام، ما نزلتش حاجة. دوس الزرار تاني وقت ما توافق.");
    return}}
  const j2=await postJSON("/api/model-setup/start",{approved:true});
  $("model-banner").hidden=true;
  add(j2.reply||"بدأت الإعداد…",false);
  if(j2.setup)showSetup(j2.setup);
  if(!setupTimer)setupTimer=setInterval(pollSetup,2000);pollSetup()}
 catch(e){add(CONN_ERR,false)}}
$("modelsetup").addEventListener("click",()=>startModelSetup(false));
/* First-run banner: shown by loadStatus when no local model is
   available; dismissing it is remembered in this browser. */
const MODEL_BANNER_DISMISSED="eve_model_banner_dismissed_v1";
$("model-banner-approve").addEventListener("click",
 ()=>startModelSetup(true));
$("model-banner-dismiss").addEventListener("click",()=>{
 try{localStorage.setItem(MODEL_BANNER_DISMISSED,"1")}catch(e){}
 $("model-banner").hidden=true;
 showNotice("تمام، مش هنزل حاجة. تقدر تثبت النموذج المحلي أي وقت "+
  "من الإعدادات.")});
function updateModelBanner(ollama){
 const banner=$("model-banner");
 let dismissed=false;
 try{dismissed=localStorage.getItem(MODEL_BANNER_DISMISSED)==="1"}
 catch(e){}
 if(!ollama||ollama.available||dismissed){banner.hidden=true;return}
 $("model-banner-text").textContent=
  "أنا شغالة دلوقتي في وضع أوفلاين من غير نموذج لغوي"+
  (ollama.reason?" — "+ollama.reason:"")+
  " بصراحة: تثبيت النموذج المحلي qwen2.5:3b هيحتاج تنزيل حوالي "+
  "٣ جيجا إجمالًا (مثبت Ollama حوالي ١ جيجا + النموذج حوالي "+
  "١٫٩ جيجا)، فخلي حوالي ٥ جيجا فاضية على الهارد. كله مجاني "+
  "ومحلي على جهازك، ومفيش حاجة هتتنزل إلا بموافقتك هنا.";
 banner.hidden=false}

/* ---------- sidebar / settings shells ---------- */
function toggleSidebar(force){
 const sb=$("sidebar");
 const open=force!==undefined?force:!sb.classList.contains("open");
 sb.classList.toggle("open",open);
 $("scrim").hidden=!open||window.innerWidth>860;
 $("menu-btn").setAttribute("aria-expanded",open?"true":"false")}
$("menu-btn").addEventListener("click",()=>toggleSidebar());
$("scrim").addEventListener("click",()=>toggleSidebar(false));
function openSettings(){$("settings-overlay").hidden=false;
 /* Never open onto a stuck "checking…" note: show the last known status (or an
    honest fallback) immediately, then refresh in the background. */
 if(statusInfo)applyStatus(statusInfo,true);else applyStatusFallback();
 loadStatus();
 $("settings-close").focus()}
function closeSettings(){$("settings-overlay").hidden=true;input.focus()}
$("settings-btn").addEventListener("click",()=>{
 toggleSidebar(false);openSettings()});
$("settings-close").addEventListener("click",closeSettings);
$("settings-overlay").addEventListener("click",e=>{
 if(e.target===$("settings-overlay"))closeSettings()});
document.addEventListener("keydown",e=>{
 if(e.key==="Escape"){toggleTools(false);toggleSidebar(false);
  if(!$("settings-overlay").hidden)closeSettings()}});
$("clear-history").addEventListener("click",()=>{
 if(!confirm("أمسح سجل المحادثات المعروض في النافذة دي؟ "+
  "ذاكرة EVE على الجهاز مش هتتمسح."))return;
 store={active:"desktop",conversations:[]};saveStore();
 try{localStorage.setItem("eve_ui_history_cleared","1")}catch(e){}
 renderHistory();renderChat();closeSettings();
 showNotice("اتمسح سجل النافذة دي. ذاكرة EVE على جهازك زي ما هي.")});

/* ---------- status / memory indicator (live, honest) ---------- */
function updateMemoryIndicator(){
 const c=activeConv();
 const ctx=c.messages.length;
 const events=statusInfo&&statusInfo.runtime?
  statusInfo.runtime.events_remembered:null;
 $("memory-indicator").innerHTML="";
 $("memory-indicator").appendChild(document.createTextNode(
  "الذاكرة والسياق: "));
 const b=document.createElement("b");
 b.textContent=events==null?"لسه ما وصلش عدد الأحداث المحفوظة":
  events+" حدث محفوظ على جهازك";
 $("memory-indicator").appendChild(b);
 $("memory-indicator").appendChild(document.createTextNode(
  " • سياق المحادثة دي: "+ctx+" رسالة"));
 $("memory-note").textContent=events==null?
  "سياق المحادثة الحالية "+ctx+" رسالة. عدد الأحداث المحفوظة "+
  "لسه ما وصلش من EVE — هيظهر أول ما فحص الحالة يرد. "+
  "الذاكرة ما بتطلعش بره الجهاز.":
  events+" حدث محفوظ على جهازك، وسياق المحادثة الحالية "+ctx+
  " رسالة. الذاكرة ما بتطلعش بره الجهاز."}
function cacheStatus(j){
 try{localStorage.setItem(STATUS_CACHE_KEY,JSON.stringify({
  version:j.version,build:j.build,build_sha_short:j.build_sha_short,
  tools:j.tools,tool_list:j.tool_list||[],ollama:j.ollama||null,
  runtime:{events_remembered:j.runtime?
   j.runtime.events_remembered:null}}))}catch(e){}}
function readCachedStatus(){
 try{const j=JSON.parse(localStorage.getItem(STATUS_CACHE_KEY)||"null");
  return (j&&typeof j==="object"&&j.version)?j:null}catch(e){return null}}
/* Paint status + settings from one status payload. fromCache=true
   labels it as the last known state and never raises the model
   banner from stale data. Build stamp (j.build, e.g. 0.35.0+abc1234)
   wins over the plain version everywhere it is shown. */
function applyStatus(j,fromCache){
 const build=j.build||j.version||"";
 const model=j.ollama&&j.ollama.available;
 const mode=(j.ollama&&j.ollama.mode)||(model?"model":"offline");
 const reason=(j.ollama&&j.ollama.reason)||"";
 $("status-dot").className=fromCache?"":"ok";
 $("status-text").textContent="متصلة • نسخة "+build+" • "+
  (mode==="model"?"وضع النموذج المحلي: "+j.ollama.model:
   "وضع أوفلاين على جهازك"+(reason?" — "+reason:""))+
  (fromCache?" (آخر حالة معروفة، بحدّثها…)":"");
 if(!fromCache)updateModelBanner(j.ollama);
 $("settings-version").textContent="نسخة "+build+
  " • كل حاجة على جهازك، ميزانية صفر";
 $("model-note").textContent=model?
  "وضع النموذج المحلي — شغال: "+j.ollama.model+
  " — ردود أذكى، ولسه كله على جهازك.":
  "وضع أوفلاين"+(reason?" — "+reason:"")+
  " النموذج المحلي (تنزيل حوالي ٣ جيجا، وحوالي ٥ جيجا فاضية "+
  "على الهارد) بيخلي الردود أذكى. التنزيل بموافقتك بس.";
 if(j.tools!=null)$("tools-note").textContent=j.tools+
  " أداة. الفحص بيجربهم كلهم ويقولك لو فيه حاجة عطلانة.";
 const hasVoice=(j.tool_list||[]).some(t=>t.id==="voice");
 $("voice-note").textContent=
  (SR?"الإملاء الصوتي متاح في النافذة دي من زرار الميكروفون، وحسب المتصفح ممكن صوتك يتعالج بره الجهاز. ":
      "الإملاء الصوتي مش متاح في النافذة دي (على ويندوز جرّب Win+H). ")+
  (hasVoice?"أداة السمع والكلام على الجهاز موجودة، وقول «ابدئي مكالمة» في الشات عشان تتكلموا.":
            "أداة السمع والكلام مش موجودة في النسخة دي.");
 renderTools(j.tool_list||[]);
 updateMemoryIndicator()}
/* No status payload yet (first run / status endpoint slow): settings
   still say something true and final-looking, never a stuck "checking…" note.
   Voice availability is known locally; memory context is local too. */
function applyStatusFallback(){
 $("model-note").textContent=
  "لسه ما وصلتش لحالة النموذج المحلي. ده مش معناه إن EVE واقفة — "+
  "جرّب تبعت رسالة في الشات، أو دوس «حاولي تاني» فوق. "+
  "التنزيل بموافقتك بس، ومفيش حاجة هتتنزل من هنا لوحدها.";
 $("voice-note").textContent=SR?
  "الإملاء الصوتي متاح في النافذة دي من زرار الميكروفون، وحسب المتصفح ممكن صوتك يتعالج بره الجهاز.":
  "الإملاء الصوتي مش متاح في النافذة دي (على ويندوز جرّب Win+H).";
 updateMemoryIndicator()}
function scheduleStatusRetry(ms){
 if(statusRetryTimer)clearTimeout(statusRetryTimer);
 statusRetryTimer=setTimeout(()=>{statusRetryTimer=null;loadStatus()},ms)}
async function loadStatus(){
 if(statusInFlight)return statusInFlight;  /* dedupe racing callers */
 statusInFlight=(async()=>{
  let lastErr=null;
  for(let attempt=0;attempt<STATUS_ATTEMPTS;attempt++){
   if(attempt)await new Promise(r=>setTimeout(r,500*attempt));
   try{const j=await fetchJSONWithTimeout(
     "/api/status",STATUS_TIMEOUT_MS);
    statusInfo=j;statusLiveOk=true;cacheStatus(j);
    $("retry").hidden=true;
    applyStatus(j,false);
    return}
   catch(e){lastErr=e}}
  /* All attempts failed. Keep the last known state on screen; only
     claim EVE is unreachable after repeated failed rounds AND no
     successful contact (chat/tool/status) since they started. */
  statusFailures++;
  $("retry").hidden=false;
  if(statusInfo)applyStatus(statusInfo,true);
  else{$("status-dot").className="";
   $("status-text").textContent=
    "لسه بحاول أوصل لـEVE على الجهاز… لو طولت دوس «حاولي تاني»";
   applyStatusFallback()}
  const recentlyOk=Date.now()-lastContactOk<300000;
  if(statusFailures>=STATUS_BANNER_AFTER&&!recentlyOk&&
   !statusLiveOk){
   $("status-dot").className="err";
   $("status-text").textContent="مش قادرة أوصل لـEVE على الجهاز";
   connNoticeShown=true;
   showNotice("مش قادرة أوصل لـEVE المحلية. اقفل البرنامج وافتحه تاني، "+
    "أو دوس «حاولي تاني».");
   scheduleStatusRetry(15000)}  /* keep trying quietly to recover */
  else scheduleStatusRetry(4000);
 })();
 try{await statusInFlight}finally{statusInFlight=null}}
$("retry").addEventListener("click",loadStatus);

/* ---------- boot: local history, seeded from backend if empty ---------- */
async function seedFromBackend(){
 const c=activeConv();
 if(c.messages.length)return;
 try{if(localStorage.getItem("eve_ui_history_cleared")==="1")return}catch(e){}
 try{const r=await fetch("/api/history?conversation_id="+
   encodeURIComponent(c.id));
  const j=await r.json();
  if(j.messages&&j.messages.length){
   c.messages=j.messages.map(m=>({
    role:m.role==="user"?"me":"eve",text:m.content,files:[]}));
   const first=c.messages.find(m=>m.role==="me");
   if(first)c.title=displayText(first.text).slice(0,48)||c.title;
   c.updated=Date.now();saveStore();renderHistory();renderChat()}}
 catch(e){}}
renderHistory();renderChat();updateSend();
/* Settings/status paint instantly from the last known status, then
   loadStatus refreshes; a slow first fetch leaves nothing stuck. */
statusInfo=readCachedStatus();
if(statusInfo)applyStatus(statusInfo,true);else applyStatusFallback();
loadStatus();seedFromBackend();
input.focus();
</script></body></html>"""


def _history_messages(runtime: Runtime, conversation_id: str) -> list[dict]:
    """Persisted turns for one conversation, oldest first.

    Reads the same conversation-context store the brain writes to.
    A live engine (same process) wins; otherwise the on-disk store is
    opened read-mostly. ``:memory:`` with no engine yet has nothing
    persisted, so the session window is the honest fallback.
    """
    engine = getattr(runtime, "_engine", None)
    if engine is not None:
        try:
            rows = engine.context.history(conversation_id, limit=100)
            return [{"role": row["role"], "content": row["content"],
                     "created": row.get("created")} for row in rows]
        except Exception:
            pass
    db_path = str(getattr(runtime, "db_path", ":memory:"))
    if db_path != ":memory:":
        try:
            from eve.context_manager import ContextManager
            with ContextManager(db_path) as context:
                rows = context.history(conversation_id, limit=100)
            return [{"role": row["role"], "content": row["content"],
                     "created": row.get("created")} for row in rows]
        except Exception:
            pass
    if conversation_id == getattr(runtime, "conversation_id", None):
        return [{"role": "user" if who == "حسين" else "assistant",
                 "content": text, "created": None}
                for who, text in getattr(runtime, "history", [])]
    return []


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
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                "connect-src 'self'; frame-ancestors 'none'; "
                "base-uri 'none'; form-action 'self'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, payload: dict, status: int = 200) -> None:
            self._send(json.dumps(payload, ensure_ascii=False).encode(),
                       "application/json; charset=utf-8", status)

        def do_GET(self) -> None:
            if not _host_is_local(self.headers.get("Host", "")):
                self._json({"reply": "طلب مرفوض."}, 403)
                return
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
                    **{k: build_info()[k] for k in
                       ("build_sha", "build_sha_short", "build")},
                    "tools": len(TOOLS),
                    "tool_names": list(TOOLS.values()),
                    "tool_list": [{"id": tool, "label": label}
                                  for tool, label in TOOLS.items()],
                    "ollama": ollama_status(timeout=0.3),
                    "runtime": runtime.status(),
                })
            elif urlparse(self.path).path == "/api/history":
                query = parse_qs(urlparse(self.path).query)
                conversation_id = query.get(
                    "conversation_id", ["desktop"])[0]
                if not _CONVERSATION_ID_RE.fullmatch(conversation_id):
                    self._json({"reply": "معرّف المحادثة مش صالح.",
                                "messages": []}, 400)
                    return
                self._json({
                    "version": __version__,
                    "conversation_id": conversation_id,
                    "messages": _history_messages(runtime,
                                                  conversation_id),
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
                page = PAGE.replace("__EVE_VERSION__", version_string())
                self._send(page.encode(), "text/html; charset=utf-8")

        def do_POST(self) -> None:
            # Localhost CSRF / DNS-rebinding defense: exact host and
            # origin, never prefixes ("127.0.0.1.evil.example" must
            # not pass).
            if not _origin_is_local(self.headers.get("Origin", "")):
                self._json({"reply": "طلب مرفوض."}, 403)
                return
            if not _host_is_local(self.headers.get("Host", "")):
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
            if not isinstance(data, dict):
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
            # Chat: an optional conversation_id selects which persisted
            # context this turn belongs to (history sidebar). Absent or
            # invalid ids keep the previous behaviour exactly.
            conversation_id = data.get("conversation_id")
            if not (isinstance(conversation_id, str)
                    and _CONVERSATION_ID_RE.fullmatch(conversation_id)):
                conversation_id = None

            def run_chat() -> str:
                if conversation_id:
                    try:
                        runtime.conversation_id = conversation_id
                    except Exception:
                        pass
                return runtime.handle(str(data.get("text", "")))

            lock = getattr(runtime, "_lock", None)
            try:
                if lock is not None:
                    with lock:  # RLock: handle() re-acquires here
                        reply = run_chat()
                else:
                    reply = run_chat()
            except Exception as error:  # internals stay internal
                from eve.security import clean_user_error
                self._json({"reply": clean_user_error(error),
                            "version": __version__}, 500)
                return
            self._json({
                "reply": reply, "version": __version__,
                "conversation_id": conversation_id or getattr(
                    runtime, "conversation_id", "desktop"),
            })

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
