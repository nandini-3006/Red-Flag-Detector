"""IN SIMPLE WORDS:
A small TEST-ONLY chat page in the browser that stands in for WhatsApp, so you can chat with the bot yourself and
watch the LangGraph work: for every message it shows the route Agent 3 chose, the graph path, whether Agent 1 /
Agent 2 ran or saved findings were reused, Agent 2's verdict and matching official reports, Panic Mode progress,
and the support case with a link that opens it in the dashboard. It is NOT part of the product (users will chat
through WhatsApp); it is a separate script that only runs on your own computer.
FLOW: browser (http://127.0.0.1:8095) -> this script -> POST <API>/api/v1/agent3 (debug endpoint, same graph as
      /api/v1/message) -> reply + "what happened" panel; case link -> dashboard (#/cases/<id>)
WHAT'S INSIDE (technical, in easy words):
- Standard library only (http.server). Listens on 127.0.0.1 only (default port 8095; a busy port is an error, never shared). Forwards ONLY to the --api URL you start it with.
- GET /         -> the chat page (one HTML page, plain JavaScript, all text rendered safely as text).
- POST /send    -> {message, user_id} forwarded to /api/v1/agent3 with a fresh message_id.
- GET /health   -> the API's /health/details (shown in the page header).
- Ready-made test scenarios (buttons): clicking a step puts that message in the input box; you press Send.
- The API needs AGENT3_DEBUG_ENDPOINT=true (else every message returns 404).
- Notifications & follow-ups (test only, nothing goes to WhatsApp): GET /notif (this user's cases, follow-up
  state, notifications), GET /notif/preview (the 6 texts), POST /notif/simulate {event} (a SIMULATED message that
  never changes the case), POST /notif/deliver (what n8n does: deliver pending, channel "simulated"),
  POST /notif/run-due {hours_ahead} (n8n's follow-up schedule with the clock moved forward). They forward to the
  API's /api/v1/test/* endpoints. Delivered notifications appear in the chat as 📣 bubbles (🧪 when simulated);
  user replies to a follow-up are simply typed in the chat.
- Language: picker (sent once with the next message) and a label with the language of the replies.
- Voice (needs VOICE_ENABLED=true and the speech service, see README "Voice"): 🎤 records, 📎 takes an audio file;
  POST /voice/transcribe puts the text in the input box to check and edit, then Send is a normal message.
  Replies are text only. GET /voice/health -> buttons stay disabled when voice is off.
Run:  .venv\\Scripts\\python scripts\\chat_web.py --api http://127.0.0.1:8001 --dashboard http://127.0.0.1:8081
      then open http://127.0.0.1:8095"""

from __future__ import annotations

import argparse
import json
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_BODY = 20_000
MAX_AUDIO = 5_000_000
CONFIG = {"api": "http://127.0.0.1:8001", "dashboard": "http://127.0.0.1:8081"}

# Best test data: each scenario is a list of messages to send in order (made-up numbers / IDs only).
SCENARIOS = [
    {
        "name": "1. Digital arrest victim (Panic Mode + matched reports + critical case)",
        "steps": [
            "I got a video call from a man in police uniform. He said he is a CBI officer and my Aadhaar is linked to a money laundering case. He said I am under digital arrest and must not tell anyone.",
            "He told me to transfer money to an RBI account for verification. I sent Rs 50,000 by UPI and now he has blocked my number.",
            "PhonePe",
            "UTR 432198765012",
            "Yesterday at 4 pm",
            "He called from +91 9123456780 and the UPI ID was rbi.verify@ybl",
            "no",
            "I called 1930 and blocked my UPI",
            "CONFIRM",
        ],
    },
    {
        "name": "2. Forwarded scam SMS (check only, NO case)",
        "steps": [
            "Is this real? 'Dear customer, your SBI account will be blocked today. Update your KYC now: http://sbi-kyc-update.xyz/login'",
            "What should I do?",
            "Thanks",
        ],
    },
    {
        "name": "3. Panic Mode + new evidence mid-way (Hinglish, the diagram's loop)",
        "steps": [
            "Maine OTP de diya tha aur ab Rs 20,000 kat gaye mere SBI account se, please help",
            "UPI se gaye",
            "UTR 412345678901",
            "Ek aur baat, unhone 9876543210 number se bhi call kiya tha",
            "kal shaam 6 baje",
            "Bank ko call karke card block kara diya",
            "show draft",
            "change amount",
            "25000",
            "CONFIRM",
        ],
    },
    {
        "name": "4. Answers to the wrong question (validation)",
        "steps": [
            "I sent Rs 15,000 to a fake customer care number on Google Pay and the money is gone",
            "Yesterday 4 pm",
            "UPI",
            "50000",
            "+91 9988776655",
            "no",
            "none",
            "change utr",
            "UTR 556677889900",
            "CONFIRM",
        ],
    },
    {
        "name": "5. Human handoff (case without Panic Mode)",
        "steps": [
            "Someone from Airtel said my SIM will be blocked today and asked me to install AnyDesk",
            "I did not install it",
            "I want to talk to a human",
        ],
    },
    {
        "name": "6. Hindi emergency",
        "steps": ["मेरे खाते से 10000 रुपये कट गए, किसी ने लिंक भेजा था", "पेटीएम", "रद्द"],
    },
    {
        "name": "7. Small talk + general question (agents reused / Agent 2 verdict hidden)",
        "steps": ["Hi", "How do UPI frauds usually work?", "thanks"],
    },
    {
        "name": "8. Case follow-up (use the 📣 panel: run follow-ups +25 h, deliver, then reply)",
        "steps": [
            "Someone took 15000 rupees from my account through UPI after I clicked a link",
            "yes I got my money back",
            "no, still not received, please help",
            "stop follow ups",
        ],
    },
]

PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Red Flag Detector · Test chat</title>
<style>
*{box-sizing:border-box}body{margin:0;font:14px/1.45 system-ui,Segoe UI,Arial,sans-serif;background:#eef1f5;color:#1f2933;height:100vh;display:flex;flex-direction:column}
header{background:#1e3a5f;color:#fff;padding:10px 16px;display:flex;gap:14px;align-items:center;flex-wrap:wrap}
header b{font-size:16px}header .pill{background:#ffffff22;border-radius:12px;padding:2px 10px;font-size:12px}
header button,header select,header input{font:inherit;border-radius:6px;border:0;padding:5px 10px}
header button{background:#f6c344;color:#1f2933;font-weight:600;cursor:pointer}
main{flex:1;display:grid;grid-template-columns:240px 1fr 460px;min-height:0}
#scen{overflow:auto;background:#fff;border-right:1px solid #d8dee6;padding:10px}
#scen h3{margin:6px 0;font-size:13px;color:#52606d}
.sc{border:1px solid #d8dee6;border-radius:8px;margin-bottom:8px}.sc summary{cursor:pointer;padding:7px 9px;font-weight:600;font-size:12.5px}
.sc button{display:block;width:100%;text-align:left;border:0;border-top:1px solid #eef1f5;background:#fff;padding:6px 9px;font:12px system-ui;cursor:pointer;color:#323f4b}
.sc button:hover{background:#fff7dd}.sc button.used{color:#9aa5b1}
#chat{display:flex;flex-direction:column;min-height:0;background:#e5ddd5}
#msgs{flex:1;overflow:auto;padding:14px}
.b{max-width:78%;padding:8px 11px;border-radius:9px;margin:6px 0;white-space:pre-wrap;word-wrap:break-word;box-shadow:0 1px 1px #0001}
.u{background:#dcf8c6;margin-left:auto}.a{background:#fff}.meta{font-size:11px;color:#7b8794;margin-top:3px}
form{display:flex;gap:8px;padding:10px;background:#f0f0f0}form textarea{flex:1;resize:none;height:46px;border-radius:8px;border:1px solid #cbd2d9;padding:8px;font:inherit}
form button{background:#128c7e;color:#fff;border:0;border-radius:8px;padding:0 18px;font-weight:600;cursor:pointer}form button:disabled{opacity:.5}
#dbg{overflow:auto;background:#fff;border-left:1px solid #d8dee6;padding:12px}
#dbg h3{margin:12px 0 6px;font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:#52606d}
.chips span{display:inline-block;background:#e4ecf7;border-radius:5px;padding:2px 7px;margin:2px;font-size:11.5px;font-family:Consolas,monospace}
.chips span.ag{background:#ffe3a3}.chips span.br{background:#c9f2d5}
.kv{display:grid;grid-template-columns:110px 1fr;gap:3px 8px;font-size:12.5px}.kv div:nth-child(odd){color:#7b8794}
.tag{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;font-weight:600}
.PANIC_MODE{background:#fde2e2;color:#b42318}.HUMAN_HANDOFF{background:#e0e7ff;color:#3730a3}.NORMAL_RESPONSE{background:#dcfce7;color:#166534}
.case{border:2px solid #b42318;border-radius:8px;padding:8px;background:#fff5f5}.case a{color:#1e3a5f;font-weight:700}
ul{margin:4px 0;padding-left:18px}li{margin:2px 0;font-size:12.5px}.muted{color:#9aa5b1}
.b.n{background:#fff8e1;border:1px solid #f6c344}.b.n.sim{background:#f3f0ff;border:1px dashed #7c3aed}
.b.n .nh{font-size:11px;font-weight:700;color:#8a6d00;margin-bottom:3px}.b.n.sim .nh{color:#6d28d9}
#np{border:2px solid #f6c344;border-radius:8px;padding:8px;margin-bottom:10px;background:#fffdf5}#np h4{margin:2px 0 6px;font-size:12.5px}
#np button{font:12px system-ui;margin:2px 2px 2px 0;padding:4px 7px;border:1px solid #cbd2d9;border-radius:5px;background:#fff;cursor:pointer}
#np select,#np input{font:12px system-ui;padding:3px;border:1px solid #cbd2d9;border-radius:5px;max-width:100%}
#np .nl{max-height:240px;overflow:auto;margin-top:6px}#np .ni{border-top:1px solid #eef1f5;padding:3px 0;font-size:11.5px}
.pill2{display:inline-block;border-radius:8px;padding:0 6px;font-size:10.5px;font-weight:700;margin-right:3px}.real{background:#dcfce7;color:#166534}.simb{background:#ede9fe;color:#6d28d9}
.sec{border:1px solid #e4e7eb;border-radius:7px;margin:5px 0;padding:4px 8px}.sec>summary{cursor:pointer;font-weight:600;font-size:12.5px}
.raw{font:11px/1.35 Consolas,monospace;background:#f5f7fa;padding:6px;max-height:320px;overflow:auto;white-space:pre-wrap;word-break:break-all}
.rf{border-collapse:collapse;width:100%;font-size:12px}.rf td{border-top:1px solid #eef1f5;padding:2px 4px;vertical-align:top}.rf .pts{font-weight:700;text-align:right;width:38px}
.g-pattern .pts{color:#b42318}.g-mitigating .pts{color:#166534}
#vbar{display:flex;gap:10px;align-items:center;padding:8px 12px;background:#fffdf5;border-top:1px solid #f6c344;font-size:12.5px}#vbar[hidden]{display:none}#vstate{flex:1}#vplay{height:30px;max-width:240px}
#vdrop{font:12px system-ui;padding:3px 9px;border:1px solid #cbd2d9;border-radius:6px;background:#fff;cursor:pointer}
form #mic,form #attach{background:#fff;color:#1f2933;border:1px solid #cbd2d9;padding:0 12px;font-size:18px}form #mic.rec{background:#b42318;color:#fff}
</style></head><body>
<header><b>🛡️ Red Flag Detector: test chat</b><span class="pill">TEST ONLY: stands in for WhatsApp</span>
<span>User: <code id="uid"></code></span>
<button id="newchat" title="Start a brand-new user / conversation">New chat</button>
<a id="dashlink" target="_blank" style="color:#f6c344">Open dashboard ↗</a>
<label title="Sent once with your next message. You can also just write: reply in Tamil">Language <select id="lang"><option value="auto">Auto</option><option value="en">English</option><option value="hinglish">Hinglish</option><option value="hi">हिंदी</option><option value="mr">मराठी</option><option value="ta">தமிழ்</option><option value="bn">বাংলা</option></select></label>
<span class="pill" id="curlang">Replies in: …</span>
<span class="pill" id="vhealth">Voice …</span>
<span class="pill" id="health">API …</span></header>
<main>
<aside id="scen">
<div id="np"><h4>📣 Notifications &amp; follow-ups (TEST)</h4>
<div class="muted" style="font-size:11.5px">Nothing is sent to WhatsApp. Real case events are made in the dashboard (claim, message to user, resolve); 🧪 simulated ones never change the case.</div>
<div><button id="nPrev">Preview all 6</button><button id="nDeliver" title="What the n8n delivery workflow does">Deliver pending (act as n8n)</button><button id="nRefresh">Refresh</button></div>
<div>Simulate: <select id="nEvent"><option>case_created</option><option>human_assigned</option><option>human_response</option><option>status_changed</option><option>case_resolved</option><option>follow_up_due</option></select> <button id="nSim">🧪 Simulate</button></div>
<div>Follow-ups due, clock +<input id="nHours" type="number" value="25" min="0" max="720" style="width:52px"> h <button id="nRun">Run now</button>
<div class="muted" style="font-size:11px">+25 h = first follow-up · +50 h = reminder · +75 h = closed (no response)</div></div>
<div id="nState" class="muted" style="font-size:11.5px;margin-top:4px">No case yet.</div><div id="nList" class="nl"></div></div>
<h3>Test scenarios: click a step, then press Send</h3></aside>
<section id="chat"><div id="msgs"></div>
<div id="vbar" hidden><span id="vstate"></span><audio id="vplay" controls hidden></audio><button type="button" id="vdrop">Discard</button></div>
<form id="f"><button type="button" id="mic" title="Record a voice note (click again to stop)" disabled>🎤</button><button type="button" id="attach" title="Use an audio file, e.g. a WhatsApp voice note" disabled>📎</button><input type="file" id="afile" accept="audio/*,.ogg,.opus,.webm,.m4a" hidden><textarea id="t" placeholder="Type like a WhatsApp user… (Enter = send, Shift+Enter = new line)"></textarea><button id="send">Send</button></form></section>
<aside id="dbg"><h3>What happened (last message)</h3><p class="muted">Send a message to see Agent 3's decision, the LangGraph path, Agent 1/2, Panic Mode and the support case.</p></aside>
</main>
<script>
const $=id=>document.getElementById(id);
const el=(tag,attrs={},...kids)=>{const e=document.createElement(tag);for(const[k,v]of Object.entries(attrs)){if(k==="class")e.className=v;else e.setAttribute(k,v)}for(const k of kids.flat()){if(k==null)continue;e.append(k.nodeType?k:document.createTextNode(String(k)))}return e};
let CFG={};let busy=false;
let langToSend=null,replyLang=null,recorder=null,recTimer=null,job=0;
function newUser(){const id="webtest-"+Math.random().toString(36).slice(2,8);localStorage.setItem("rfd_uid",id);$("uid").textContent=id;$("msgs").innerHTML="";if(typeof SHOWN!=="undefined")SHOWN=new Set();document.querySelectorAll(".sc button").forEach(b=>b.classList.remove("used"));$("dbg").innerHTML='<h3>What happened (last message)</h3><p class="muted">New conversation started.</p>';$("lang").value="auto";langToSend=null;replyLang=null;$("curlang").textContent="Replies in: …";dropRecording();}
function uid(){return localStorage.getItem("rfd_uid")}
// WhatsApp-style *bold*, rendered safely (text nodes only)
function rich(text){const out=el("div");const parts=String(text).split(/(\*[^*\n]+\*)/g);for(const p of parts){if(/^\*[^*\n]+\*$/.test(p))out.append(el("b",{},p.slice(1,-1)));else for(const q of p.split(/(https?:\/\/[^\s*]+[^\s*.,;:!?)])/g)){if(safeLink(q))out.append(el("a",{href:q,target:"_blank",rel:"noopener noreferrer"},q));else out.append(document.createTextNode(q))}}return out}
// Clickable: only our own dashboard and the official portal. Scam links quoted in a chat must never become clickable.
function safeLink(q){try{const o=new URL(q).origin;return /^https?:/.test(q)&&(o==="https://cybercrime.gov.in"||(CFG&&CFG.dashboard&&o===new URL(CFG.dashboard).origin))}catch(e){return false}}
function bubble(who,text,meta){const b=el("div",{class:"b "+who},rich(text));if(meta)b.append(el("div",{class:"meta"},meta));$("msgs").append(b);$("msgs").scrollTop=1e9}
// ---- voice: record or pick a file -> transcript in the input box -> you check / edit it -> Send (a normal message)
function vstate(text,audio){$("vbar").hidden=!text;$("vstate").textContent=text||"";const p=$("vplay");if(!audio){p.pause();if(p.src)URL.revokeObjectURL(p.src);p.removeAttribute("src");p.hidden=true}else{p.src=URL.createObjectURL(audio);p.hidden=false}}
function dropRecording(){job++;clearInterval(recTimer);if(recorder){const r=recorder;recorder=null;r.onstop=null;if(r.state!=="inactive")r.stop();r.stream.getTracks().forEach(t=>t.stop())}$("mic").classList.remove("rec");vstate("")}
async function record(){
 if(recorder){recorder.stop();return}
 let stream;try{stream=await navigator.mediaDevices.getUserMedia({audio:true})}catch(e){vstate("🎤 No microphone access: allow it in the browser (icon next to the address), then try again. "+e.name);return}
 dropRecording();const parts=[],started=Date.now(),r=recorder=new MediaRecorder(stream);
 r.ondataavailable=e=>parts.push(e.data);
 r.onstop=()=>{clearInterval(recTimer);recorder=null;$("mic").classList.remove("rec");stream.getTracks().forEach(t=>t.stop());transcribe(new Blob(parts,{type:r.mimeType}))};
 r.start();$("mic").classList.add("rec");
 const tick=()=>{const s=Math.floor((Date.now()-started)/1000);vstate(`🔴 Recording ${s} s · click 🎤 again to stop (max 110 s)`);if(s>=110)r.stop()};tick();recTimer=setInterval(tick,500);
}
async function transcribe(blob){
 const mine=++job;vstate("⏳ Uploaded. Writing down what was said… (about 15-40 s; faster when you pick the language above; nothing is saved)",blob);
 try{const r=await fetch("/voice/transcribe",{method:"POST",headers:{"Content-Type":blob.type||"audio/ogg","X-User-Id":uid(),...($("lang").value!=="auto"?{"X-Language":$("lang").value}:{})},body:blob});
  const d=await r.json().catch(()=>({}));if(mine!==job)return;
  if(!r.ok){$("vstate").textContent="⚠️ "+((d.detail||{}).message||d.error||"Error "+r.status);return}
  $("t").value=d.transcript;$("t").focus();
  const why={low_confidence:"may be misheard",important_details:"contains money, numbers or a bank",incident_details:"will go into the complaint"};
  $("vstate").textContent=`🎤 ${d.detected_language} · confidence ${Math.round(d.confidence*100)}% · `+(d.needs_confirmation?"⚠️ CHECK the text below ("+d.confirmation_reasons.map(x=>why[x]).join(", ")+"), correct it, then Send":"check the text below, then Send");
 }catch(e){if(mine===job)$("vstate").textContent="⚠️ Could not reach the test chat server: "+e}
}
// ---- full Agent 1 / Agent 2 output (from the debug endpoint: triage, investigation_detail, saved_findings)
function sec(title,open,...kids){const x=el("details",{class:"sec"},el("summary",{},title),...kids);if(open)x.open=true;return x}
function kv(rows){return el("div",{class:"kv"},rows.filter(r=>r[1]!==undefined&&r[1]!==null&&r[1]!=="").flatMap(([k,v])=>[el("div",{},k),el("div",{},v)]))}
function raw(obj){return sec("raw JSON",false,el("pre",{class:"raw"},JSON.stringify(obj,null,2)))}
function day(x){return x?String(x).slice(0,10):""}
function agent1(box,d,path){
 const t=d.triage;box.append(el("h3",{},"Agent 1: triage"));
 if(!t){box.append(el("div",{class:"muted"},path.includes("reuse_findings")?"Not run for this message: Agent 3 reused the saved findings.":"Not run for this message."));return}
 box.append(sec(`${t.intent} · urgency ${t.urgency} · route ${t.route}`,true,
  kv([["intent",t.intent],["language",t.language],["urgency",t.urgency],["route",t.route],["confidence",(t.confidence??0).toFixed(2)],
      ["classifier",t.classifier+(t.fallback_reason?` (${t.fallback_reason})`:"")],
      ["needs Agent 2",String(t.requires_investigation)],["urgent action",String(t.requires_urgent_action)],["needs clarification",String(t.requires_clarification)],
      ["reason",t.reason]]),
  el("div",{class:"muted"},"Signals:"),el("div",{class:"chips"},(t.signals||[]).length?t.signals.map(s=>el("span",{},s)):el("span",{},"none")),raw(t)));
}
function reportList(reps){return el("ul",{},reps.map(r=>el("li",{},
  /^https?:\/\//i.test(r.url||"")?el("a",{href:r.url,target:"_blank",rel:"noopener noreferrer"},(r.title||"(untitled)").slice(0,120)):(r.title||"(untitled)").slice(0,120),
  el("span",{class:"muted"},` · ${r.source_name||""} ${day(r.published_at)} · ${r.match_type}${r.similarity!=null?" "+Number(r.similarity).toFixed(2):""}${r.verification_status?" · "+r.verification_status:""}`))))}
function agent2(box,d,path){
 const x=d.investigation_detail,saved=d.saved_findings;box.append(el("h3",{},"Agent 2: investigation"));
 if(!x){box.append(el("div",{class:"muted"},path.includes("run_investigation")?"Agent 2 failed (see notes).":"Not run for this message."));}
 else{
  const tot=(x.risk_factors||[]).reduce((a,f)=>a+f.points,0);
  box.append(sec(`${x.verdict} · risk ${x.risk_score}/100 (${x.risk_level}) · ${x.scam_category}`,true,
   kv([["verdict",x.verdict],["risk",`${x.risk_score}/100 · ${x.risk_level}`],["confidence",(x.confidence??0).toFixed(2)],["category",x.scam_category],
       ["method",x.analysis_method],["escalation",x.escalation?.level],["time",`${x.duration_ms} ms`]]),
   el("p",{},x.explanation||"")));
  box.append(sec(`Why this score: ${(x.risk_factors||[]).length} factors (sum ${tot}${tot!==x.risk_score?", then floors/caps":""})`,true,
   el("table",{class:"rf"},(x.risk_factors||[]).map(f=>el("tr",{class:"g-"+f.group},el("td",{class:"pts"},(f.points>0?"+":"")+f.points),el("td",{},f.label),el("td",{class:"muted"},f.group))))));
  box.append(sec(`Tactics found: ${(x.tactics||[]).length}`,false,el("ul",{},(x.tactics||[]).map(t=>el("li",{},el("b",{},t.tactic),` (${t.source}) `,el("span",{class:"muted"},t.evidence?`"${t.evidence}"`:""))))));
  box.append(sec(`Links / numbers / IDs: ${(x.indicators||[]).length}`,false,el("ul",{},(x.indicators||[]).map(i=>el("li",{},`${i.kind}: `,el("b",{},i.normalized),i.is_official?" ✅ official":"",el("span",{class:"muted"},(i.risk_notes||[]).length?" · "+i.risk_notes.join("; "):""))))));
  const reps=x.matched_reports||[];
  box.append(sec(`Matched reports from the database: ${reps.length}`,true,reps.length?reportList(reps):el("div",{class:"muted"},"No stored report matched.")));
  if((x.matched_campaigns||[]).length)box.append(sec(`Campaigns: ${x.matched_campaigns.length}`,false,el("ul",{},x.matched_campaigns.map(c=>el("li",{},`${c.label} · ${c.status} · ${c.distinct_observations} reports`)))));
  box.append(sec(`Evidence retrieved: ${(x.evidence||[]).length}`,false,el("ul",{},(x.evidence||[]).map(e=>el("li",{},el("b",{},(e.title||"").slice(0,100)),el("span",{class:"muted"},` · ${e.source_name} (${e.source_type}, ${e.verification_status}, reliability ${e.reliability})`),el("div",{},(e.snippet||"").slice(0,240)))))));
  box.append(sec("Warning signs · confidence notes · limits",false,
   el("ul",{},(x.warning_signs||[]).map(w=>el("li",{},`[${w.severity}] ${w.label}`))),
   el("div",{class:"muted"},"Confidence notes:"),el("ul",{},(x.confidence_notes||[]).map(n=>el("li",{},n))),
   el("div",{class:"muted"},"Contradictions / limits:"),el("ul",{},[...(x.contradictions||[]),...(x.limitations||[])].map(n=>el("li",{},n)))));
  box.append(raw(x));
 }
 if(saved){box.append(sec(`Saved findings used by the case: ${saved.verdict} · ${saved.risk_score}/100 · ${saved.scam_category}`,!x,
   el("div",{class:"muted"},"What Agent 3 keeps for this conversation (a weaker or unrelated check never overwrites it)."),
   reportList((saved.matched_reports||[]).filter(r=>r.match_type!=="category")),raw(saved)));}
}
const AGENT_NODES={run_triage:1,run_investigation:1};const BRANCH={respond:1,incident_collector:1,support_case:1};
function showDebug(d,ms){
 const c=d.controller||{},inv=d.investigation||{},cs=d.support_case,path=d.graph_path||[],box=$("dbg");box.innerHTML="";
 box.append(el("h3",{},"Action"),el("span",{class:"tag "+d.action},d.action),el("span",{class:"muted"},`  ${ms} ms · reply source: ${d.response_source}`));
 box.append(el("h3",{},"Agent 3: Conversation Manager"),el("div",{class:"kv"},el("div",{},"route"),el("div",{},c.route||"—"),el("div",{},"why"),el("div",{},(c.reasons||[]).join("; ")||"—"),
   el("div",{},"Agent 1"),el("div",{},path.includes("run_triage")?"ran":"skipped (saved findings reused)"),el("div",{},"Agent 2"),el("div",{},path.includes("run_investigation")?"ran":"skipped"),
   el("div",{},"new evidence"),el("div",{},(c.new_indicators||[]).join(", ")||"—"),el("div",{},"history from"),el("div",{},d.cache||"—")));
 box.append(el("h3",{},"LangGraph path"),el("div",{class:"chips"},path.length?path.map(n=>el("span",{class:AGENT_NODES[n]?"ag":(BRANCH[n]?"br":"")},n)):el("span",{},"duplicate message: graph not run")));
 agent1(box,d,path);agent2(box,d,path);
 if(d.workflow_status&&d.workflow_status!=="idle"){const got=Object.entries(d.collected||{});box.append(el("h3",{},`Panic Mode: ${d.workflow_status}`),
   el("div",{class:"kv"},el("div",{},"next question"),el("div",{},d.pending_question||"—")),
   el("ul",{},got.map(([k,v])=>el("li",{},`${k}: `,v.status==="provided"?el("b",{},String(v.value)):el("span",{class:"muted"},v.status)))));}
 if(cs){const href=`${CFG.dashboard}/#/cases/${cs.id}`;box.append(el("h3",{},"Support case"),el("div",{class:"case"},el("div",{},el("b",{},cs.case_ref),`  ${cs.priority} · ${cs.status}`),el("div",{},`team ${cs.team_code||"—"}`),
   el("a",{href,target:"_blank"},"Open this case in the dashboard ↗"),el("div",{class:"muted"},"In the dashboard pick an agent (e.g. demo.supervisor) first.")));}
 else box.append(el("h3",{},"Support case"),el("div",{class:"muted"},"No case for this conversation (only Panic Mode or a human request opens one)."));
 if((d.notes||[]).length)box.append(el("h3",{},"Notes"),el("ul",{},d.notes.map(n=>el("li",{},n))));
}
async function send(text){
 text=text.trim();if(!text||busy||recorder)return;dropRecording();const body={message:text,user_id:uid()};if(langToSend)body.language=langToSend;busy=true;$("send").disabled=true;bubble("u",text);$("t").value="";
 const typing=el("div",{class:"b a meta"},"typing… (Agent 1 / Agent 2 / Gemini can take a few seconds)");$("msgs").append(typing);$("msgs").scrollTop=1e9;
 const t0=performance.now();
 try{const r=await fetch("/send",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
  const d=await r.json();typing.remove();
  if(!r.ok){bubble("a","⚠️ Error "+r.status+": "+(d.detail||d.error||JSON.stringify(d)));return}
  const ms=Math.round(performance.now()-t0);bubble("a",d.reply,`${d.action} · ${ms} ms`);
  if(body.language===langToSend)langToSend=null;replyLang=d.preferred_language||replyLang;$("curlang").textContent="Replies in: "+(replyLang||"…")+(d.detected_language&&d.detected_language!==replyLang?` (last message: ${d.detected_language})`:"");
  showDebug(d,ms);loadNotif();
 }catch(e){typing.remove();bubble("a","⚠️ Could not reach the test chat server: "+e)}
 finally{busy=false;$("send").disabled=false;$("t").focus()}
}
// ---- notifications & follow-ups (test only)
let SHOWN=new Set();
function noteBubble(n){const sim=n.simulated;const b=el("div",{class:"b n"+(sim?" sim":"")},el("div",{class:"nh"},sim?"🧪 SIMULATED notification (not a real case event)":`📣 Case notification · ${n.event} · delivered (${n.delivery_channel||"simulated"})`),rich(n.text));$("msgs").append(b);$("msgs").scrollTop=1e9}
async function loadNotif(){if(!uid())return;let d;try{const r=await fetch("/notif?user_id="+encodeURIComponent(uid()));if(!r.ok){$("nState").textContent="Notifications API: "+r.status+" (needs AGENT3_DEBUG_ENDPOINT=true)";return}d=await r.json()}catch(e){return}
 const cs=d.cases||[];if(!cs.length){$("nState").textContent="No case yet (Panic Mode or 'talk to a human' opens one).";$("nList").innerHTML="";return}
 const c=cs[cs.length-1],fu=c.follow_up||{};$("nState").innerHTML="";
 $("nState").append(el("div",{},el("b",{},c.case_ref),` ${c.status} · ${c.scam_category} · money lost: ${c.money_lost?"yes":"no"}`),
  el("div",{},`follow-up: ${fu.status||"none"}${fu.opted_out?" (opted out)":""} · question: ${fu.question||c.follow_up_question} · reminders: ${fu.reminders_sent||0}${fu.needs_attention?" · ⚠️ needs help":""}`),
  fu.due_at&&fu.status==="scheduled"?el("div",{},"first follow-up due: "+String(fu.due_at).slice(0,16).replace("T"," ")+" UTC"):"",
  (fu.replies||[]).length?el("div",{},"last reply: "+fu.replies[fu.replies.length-1].outcome+" — “"+fu.replies[fu.replies.length-1].text+"”"):"");
 $("nList").innerHTML="";
 for(const n of [...d.notifications].reverse())$("nList").append(el("div",{class:"ni"},el("span",{class:"pill2 "+(n.simulated?"simb":"real")},n.simulated?"SIMULATED":"REAL"),el("b",{},n.event),` · ${n.status} · ${String(n.created_at).slice(11,19)}`));
 for(const n of d.notifications){if(n.status==="delivered"&&!SHOWN.has(n.id)){SHOWN.add(n.id);noteBubble(n)}}}
async function npost(path,body){const r=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body||{})});const d=await r.json().catch(()=>({}));if(!r.ok)alert("Error "+r.status+": "+(d.detail||d.error||JSON.stringify(d)));return d}
$("nRefresh").onclick=loadNotif;
$("nDeliver").onclick=async()=>{const d=await npost("/notif/deliver");$("nState").prepend(el("div",{},`delivered ${d.delivered??0} pending notification(s)`));loadNotif()};
$("nSim").onclick=async()=>{await npost("/notif/simulate",{user_id:uid(),event:$("nEvent").value});loadNotif()};
function followUpWhy(c){if(!c)return "This chat has no case yet, so there is nothing to follow up.";const f=c.follow_up||{},t=v=>String(v||"").slice(0,16).replace("T"," ")+" UTC",r=c.case_ref;
 if(c.status==="RESOLVED")return `${r} is RESOLVED, so its follow-ups are stopped. This is correct: the user gets the "case resolved" notification instead. To test a follow-up, use a case that is not resolved.`;
 if(f.opted_out)return `${r}: the user said stop, so no follow-ups are sent.`;
 if(f.status==="scheduled")return `${r}: first follow-up is not due until ${t(f.due_at)}. Use a bigger + hours value.`;
 if(f.status==="awaiting_reply")return Number(f.reminders_sent)?`${r}: follow-up and reminder are sent, waiting for the user's reply. It closes at ${t(f.close_at)}.`:`${r}: follow-up is sent, waiting for the user's reply. The reminder is due ${t(f.reminder_due_at)}.`;
 if(f.status==="completed")return `${r}: the user already answered the follow-up.`;
 if(f.status==="no_response")return `${r}: closed, the user did not answer the follow-up or the reminder.`;
 return `${r} has no follow-up scheduled.`}
$("nRun").onclick=async()=>{const d=await npost("/notif/run-due",{hours_ahead:Number($("nHours").value)||0});if(d.follow_ups_sent===undefined)return;let why="";try{const r=await fetch("/notif?user_id="+encodeURIComponent(uid()));if(r.ok)why=followUpWhy(((await r.json()).cases||[]).slice(-1)[0])}catch(e){}
 const n=d.follow_ups_sent+d.reminders_sent;alert(`This chat: ${why||"could not read the case."} | All test cases: sent ${d.follow_ups_sent}, reminders ${d.reminders_sent}, closed ${d.closed_no_response}.`+(n?' Press "Deliver pending" to receive them now.':""));loadNotif()};
$("nPrev").onclick=async()=>{const r=await fetch("/notif/preview?user_id="+encodeURIComponent(uid()));const d=await r.json();if(!r.ok){alert(d.detail||"No case yet");return}
 const box=$("dbg");box.innerHTML="";box.append(el("h3",{},`Preview: all 6 notifications for ${d.case_ref} (not sent)`),el("div",{class:"muted"},`follow-up question chosen for this case: ${d.question}`));
 for(const i of d.items)box.append(el("h3",{},i.event),el("div",{class:"b n"},rich(i.text)))};
setInterval(loadNotif,4000);
$("f").addEventListener("submit",e=>{e.preventDefault();send($("t").value)});
$("t").addEventListener("keydown",e=>{if(e.key==="Enter"&&!e.shiftKey){e.preventDefault();send($("t").value)}});
$("newchat").onclick=newUser;
$("lang").onchange=()=>{langToSend=$("lang").value};
$("mic").onclick=record;$("vdrop").onclick=dropRecording;$("attach").onclick=()=>$("afile").click();
$("afile").onchange=()=>{const f=$("afile").files[0];$("afile").value="";if(f)transcribe(f)};
async function voiceHealth(){let ok=false,t="Voice off";try{const r=await fetch("/voice/health");const h=await r.json();if(r.ok&&h.stt){ok=h.stt.available;t=ok?"Voice ready":"Voice: model missing"}else if(r.ok)t="Voice service not running"}catch(e){}
 $("vhealth").textContent=t;$("mic").disabled=$("attach").disabled=!ok}
voiceHealth();setInterval(voiceHealth,30000);
(async()=>{
 CFG=await (await fetch("/config")).json();$("dashlink").href=CFG.dashboard;
 for(const sc of CFG.scenarios){const d=el("details",{class:"sc"},el("summary",{},sc.name));
  sc.steps.forEach((m,i)=>{const b=el("button",{title:"Put this message in the input box"},`${i+1}. ${m}`);b.onclick=()=>{$("t").value=m;b.classList.add("used");$("t").focus()};d.append(b)});
  $("scen").append(d)}
 if(!uid())newUser();else $("uid").textContent=uid();
 try{const h=await (await fetch("/health")).json();$("health").textContent=h.database==="ok"?`API ok · checkpoint ${(h.langgraph_checkpoint||{}).mode||"?"} · redis ${h.redis}`:"API problem: "+JSON.stringify(h)}catch(e){$("health").textContent="API not reachable"}
})();
</script></body></html>"""


def _forward(method: str, path: str, body: dict | bytes | None = None, headers: dict | None = None) -> tuple[int, bytes]:
    data = json.dumps(body).encode("utf-8") if isinstance(body, dict) else body
    req = urllib.request.Request(
        CONFIG["api"] + path, data=data, method=method, headers=headers or {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return 502, json.dumps({"error": f"API not reachable at {CONFIG['api']}: {exc}"}).encode()


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _user_query(self) -> str | None:
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        user = (query.get("user_id") or [""])[0].strip()[:64]
        return urllib.parse.urlencode({"user_id": user, "channel": "web_test"}) if user else None

    def do_GET(self) -> None:  # noqa: N802
        route = urllib.parse.urlsplit(self.path).path
        if route in ("/notif", "/notif/preview"):
            q = self._user_query()
            if q is None:
                self._send(400, b'{"error":"user_id is required"}')
                return
            target = "/api/v1/test/notifications" + ("/preview" if route == "/notif/preview" else "")
            self._send(*_forward("GET", f"{target}?{q}"))
            return
        if self.path in ("/", "/index.html"):
            self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
        elif self.path == "/config":
            self._send(200, json.dumps({"dashboard": CONFIG["dashboard"], "scenarios": SCENARIOS}).encode("utf-8"))
        elif self.path == "/health":
            self._send(*_forward("GET", "/health/details"))
        elif self.path == "/voice/health":
            self._send(*_forward("GET", "/api/v1/voice/health"))
        else:
            self._send(404, b'{"error":"not found"}')

    def _json_body(self) -> dict | None:
        length = int(self.headers.get("Content-Length") or 0)
        if length < 0 or length > MAX_BODY:
            return None
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def _voice(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_AUDIO:
            self.close_connection = True
            self._send(413, b'{"error":"recording is empty or larger than 5 MB"}')
            return
        headers = {k: self.headers[k] for k in ("Content-Type", "X-User-Id", "X-Language") if self.headers.get(k)}
        self._send(*_forward("POST", "/api/v1/voice/transcribe", self.rfile.read(length), {**headers, "X-Channel": "web_test"}))

    def do_POST(self) -> None:  # noqa: N802
        if self.path == "/voice/transcribe":
            self._voice()
            return
        if self.path in ("/notif/simulate", "/notif/deliver", "/notif/run-due"):
            data = self._json_body()
            if data is None:
                self._send(400, b'{"error":"bad JSON"}')
                return
            if self.path == "/notif/simulate":
                body = {"user_id": str(data.get("user_id") or "")[:64], "event": str(data.get("event") or "")[:32], "channel": "web_test"}
                self._send(*_forward("POST", "/api/v1/test/notifications/simulate", body))
            elif self.path == "/notif/deliver":
                self._send(*_forward("POST", "/api/v1/test/notifications/deliver-pending", {}))
            else:
                try:
                    hours = max(0.0, min(float(data.get("hours_ahead") or 0), 720.0))
                except (TypeError, ValueError):
                    hours = 0.0
                self._send(*_forward("POST", "/api/v1/test/followups/run-due", {"hours_ahead": hours}))
            return
        if self.path != "/send":
            self._send(404, b'{"error":"not found"}')
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            self._send(413, b'{"error":"message too large"}')
            return
        try:
            data = json.loads(self.rfile.read(length))
            message = str(data.get("message") or "").strip()
            user = str(data.get("user_id") or "").strip()[:64]
        except (ValueError, AttributeError):
            self._send(400, b'{"error":"bad JSON"}')
            return
        if not message or not user:
            self._send(400, b'{"error":"message and user_id are required"}')
            return
        body = {"message": message[:5000], "user_id": user, "message_id": str(uuid.uuid4()), "channel": "web_test",
                "language": data.get("language")}
        self._send(*_forward("POST", "/api/v1/agent3", body))

    def log_message(self, fmt: str, *args) -> None:  # keep the console quiet (messages are not logged)
        return


class _Server(ThreadingHTTPServer):
    # On Windows, address reuse lets two programs share one port silently (requests then go to the other
    # program). Refuse instead, so a busy port gives a clear error.
    allow_reuse_address = False
    daemon_threads = True


def main() -> None:
    ap = argparse.ArgumentParser(description="Test-only browser chat for the Red Flag Detector API")
    ap.add_argument("--api", default=CONFIG["api"], help="API base URL (default http://127.0.0.1:8001)")
    ap.add_argument("--dashboard", default=CONFIG["dashboard"], help="dashboard URL for case links")
    ap.add_argument("--port", type=int, default=8095)
    args = ap.parse_args()
    CONFIG["api"] = args.api.rstrip("/")
    CONFIG["dashboard"] = args.dashboard.rstrip("/")
    try:
        server = _Server(("127.0.0.1", args.port), Handler)
    except OSError:
        raise SystemExit(f"Port {args.port} is already in use. Start with another one, e.g. --port 8099")
    print(f"Test chat: http://127.0.0.1:{args.port}   (API {CONFIG['api']}, dashboard {CONFIG['dashboard']})  Ctrl+C to stop",
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
