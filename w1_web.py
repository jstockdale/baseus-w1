#!/usr/bin/env python3
"""Local web dashboard for the Baseus W1 — status, live snapshot, controls,
the MCP/web audit log, and recordings. Served on localhost by default (no auth);
set W1_WEB_HOST=0.0.0.0 to expose on the LAN (add your own auth/firewall first).

All actions go through w1_core (the same code the MCP server uses) and are written
to the shared audit log with source="web".
"""
import collections
import datetime
import os
import subprocess
import threading
import time

from flask import Flask, Response, abort, jsonify, request, send_file

import w1_core as core

app = Flask(__name__)

# ---- Local motion monitor -------------------------------------------------
# The camera's own motion events don't surface locally without the cloud, so we
# watch the stream ourselves (frame differencing) and, on motion, flash the
# dashboard, log the event with a thumbnail, and optionally record a clip.
MOTIONDIR = os.path.join(core.BASE, "motion")
# Mean-abs-diff thresholds, calibrated to this camera: a static scene's ambient
# sensor noise tops out ~0.002, so even "high" sits ~4x above the noise floor.
THRESHOLDS = {"low": 0.050, "medium": 0.020, "high": 0.008}


class MotionMonitor:
    def __init__(self):
        self.thread = None
        self.running = False
        self.auto_record = False
        self.sensitivity = "medium"
        self.cooldown_s = 15
        self.last_score = 0.0
        self.error = ""
        self.events = collections.deque(maxlen=50)

    def state(self):
        return {
            "running": self.running, "auto_record": self.auto_record,
            "sensitivity": self.sensitivity, "last_score": round(self.last_score, 3),
            "error": self.error, "events": list(self.events),
        }

    def start(self, auto_record=False, sensitivity="medium"):
        self.stop()
        self.auto_record = bool(auto_record)
        self.sensitivity = sensitivity if sensitivity in THRESHOLDS else "medium"
        self.error = ""
        self.running = True
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False
        t = self.thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=5)
        self.thread = None

    def _loop(self):
        threshold = THRESHOLDS[self.sensitivity]
        next_ok = 0.0
        try:
            for score in core.motion_score_stream():
                if not self.running:
                    break
                self.last_score = score
                now = time.time()
                if score >= threshold and now >= next_ok:
                    next_ok = now + self.cooldown_s
                    self._on_motion(score)
        except Exception as e:  # noqa: BLE001
            self.error = str(e)
            core.write_audit("motion_monitor", {}, False, f"stopped: {e}", "system")
        self.running = False

    def _on_motion(self, score):
        ts = datetime.datetime.now()
        ev = {"ts": ts.isoformat(timespec="seconds"), "score": round(score, 3),
              "thumb": None, "clip": None}
        try:
            os.makedirs(MOTIONDIR, exist_ok=True)
            name = f"motion-{ts.strftime('%Y%m%d-%H%M%S')}.jpg"
            with open(os.path.join(MOTIONDIR, name), "wb") as fh:
                fh.write(core.snapshot_bytes())
            ev["thumb"] = name
        except Exception:  # noqa: BLE001
            pass
        if self.auto_record:
            try:
                path, _ = core.record_clip(8)
                ev["clip"] = os.path.basename(path)
            except Exception as e:  # noqa: BLE001
                ev["clip"] = f"error: {e}"
        self.events.appendleft(ev)
        got_clip = ev["clip"] and not str(ev["clip"]).startswith("error")
        core.write_audit("motion", {"score": round(score, 3)}, True,
                         "motion detected" + (f" + clip {ev['clip']}" if got_clip else ""), "system")


monitor = MotionMonitor()

# Recordings are HEVC in a Matroska (.mkv) container — great for archival, but
# browsers can't play them. For in-browser playback we transcode on demand to
# H.264/AAC MP4 (plays in Chrome and Firefox) and cache the result next to the
# source. The transcode is fast (a few seconds for a short clip; see docs).
PLAYDIR = os.path.join(core.RECDIR, "_play")


def _playable(name):
    """Return the path to a browser-playable MP4 for recording `name`,
    transcoding (and caching) it on first request. Raises on failure."""
    src = os.path.join(core.RECDIR, os.path.basename(name))
    if not os.path.isfile(src):
        return None
    os.makedirs(PLAYDIR, exist_ok=True)
    out = os.path.join(PLAYDIR, os.path.splitext(os.path.basename(name))[0] + ".mp4")
    # Reuse the cached MP4 only if it is newer than its source.
    if os.path.isfile(out) and os.path.getmtime(out) >= os.path.getmtime(src) and os.path.getsize(out):
        return out
    tmp = out + ".tmp.mp4"
    r = subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", src,
         "-vf", "scale=-2:720", "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
         "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", tmp],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=180,
    )
    if r.returncode != 0 or not os.path.exists(tmp) or not os.path.getsize(tmp):
        if os.path.exists(tmp):
            os.remove(tmp)
        raise RuntimeError((r.stderr or b"").decode("utf-8", "replace")[-300:] or "transcode failed")
    os.replace(tmp, out)
    return out

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>W1 Camera</title>
<style>
 :root{color-scheme:dark}
 body{margin:0;background:#0f1115;color:#e6e8ec;font:14px/1.5 system-ui,sans-serif}
 header{padding:14px 20px;background:#161922;border-bottom:1px solid #262b36;display:flex;align-items:center;gap:12px}
 header h1{font-size:16px;margin:0;font-weight:600}
 .dot{width:9px;height:9px;border-radius:50%;background:#555}
 .dot.on{background:#34d399}.dot.off{background:#f87171}
 main{display:grid;grid-template-columns:minmax(0,1.3fr) minmax(0,1fr);gap:16px;padding:16px;max-width:1200px;margin:0 auto}
 .card{background:#161922;border:1px solid #262b36;border-radius:10px;padding:14px}
 .card h2{font-size:12px;letter-spacing:.06em;text-transform:uppercase;color:#8b93a1;margin:0 0 10px}
 img#snap{width:100%;border-radius:8px;background:#000;display:block;aspect-ratio:16/9;object-fit:cover;cursor:zoom-in}
 .row{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
 .grid{display:grid;grid-template-columns:1fr 1fr;gap:6px 14px;font-size:13px}
 .grid b{color:#aab2c0;font-weight:500}
 button{background:#232834;color:#e6e8ec;border:1px solid #333a49;border-radius:7px;padding:7px 11px;cursor:pointer;font:inherit}
 button:hover{background:#2b3240}
 button.on{background:#134e3a;border-color:#1c6b50}
 select,input[type=number]{background:#232834;color:#e6e8ec;border:1px solid #333a49;border-radius:7px;padding:6px}
 input[type=range]{vertical-align:middle}
 table{width:100%;border-collapse:collapse;font-size:12px}
 td,th{text-align:left;padding:4px 6px;border-bottom:1px solid #20242e;vertical-align:top}
 th{color:#8b93a1;font-weight:500}
 .bad{color:#f87171}.ok{color:#8b93a1}.src{color:#6b7280}
 .who-human{color:#60a5fa;font-weight:600}.who-agent{color:#c084fc;font-weight:600}.who-system{color:#f59e0b;font-weight:600}
 a{color:#60a5fa}
 .muted{color:#6b7280;font-size:12px}
 label{display:inline-flex;align-items:center;gap:6px}
 details.adv{border-top:1px solid #262b36;padding-top:10px}
 details.adv summary{cursor:pointer;color:#8b93a1;font-size:11px;letter-spacing:.06em;text-transform:uppercase;user-select:none}
 .danger{border-top:1px solid #3a2328;margin-top:12px;padding-top:10px}
 .danger .muted{color:#b06b72}
 button.dz{background:#2a1618;border-color:#5b2a2f;color:#f3b0b0}
 button.dz:hover{background:#3a1d20}
 #motionbanner{display:none;background:#5b2a2f;color:#ffd9dc;padding:8px 12px;border-radius:8px;margin-bottom:10px;font-weight:600}
 .mthumb{width:64px;height:36px;object-fit:cover;border-radius:4px;background:#000;vertical-align:middle;cursor:pointer}
 .mthumb:hover{outline:2px solid #3a4658}
 #theater{display:none;background:#0d0f14;border-bottom:1px solid #262b36;padding:12px 16px}
 #theater.show{display:block}
 #theater .twrap{max-width:1600px;margin:0 auto}
 #theater #snap{aspect-ratio:auto;max-height:74vh;object-fit:contain;cursor:default;border-radius:10px}
 #theater .tbar{display:flex;gap:8px;align-items:center;margin-top:8px}
 button.tbtn.on{background:#1d2742;border-color:#2f4473}
 #modal{display:none;position:fixed;inset:0;background:rgba(0,0,0,.82);z-index:50;align-items:center;justify-content:center;padding:24px}
 #modal.show{display:flex}
 .modal-box{position:relative;max-width:min(1100px,95vw);max-height:92vh;background:#161922;border:1px solid #262b36;border-radius:12px;padding:12px}
 .modal-box img,.modal-box video{max-width:100%;max-height:78vh;border-radius:8px;display:block;background:#000}
 .modal-cap{margin-top:10px;color:#aab2c0;font-size:13px;display:flex;align-items:center;gap:14px;flex-wrap:wrap}
 .modal-x{position:absolute;top:-13px;right:-13px;background:#232834;border:1px solid #333a49;color:#e6e8ec;border-radius:50%;width:30px;height:30px;cursor:pointer;font-size:13px;line-height:1}
 .modal-fs{position:absolute;top:-13px;right:28px;background:#232834;border:1px solid #333a49;color:#e6e8ec;border-radius:15px;height:30px;padding:0 12px;cursor:pointer;font-size:12px}
 img#snap:fullscreen,#modalimg:fullscreen,#modalvid:fullscreen{width:100vw;height:100vh;object-fit:contain;background:#000;cursor:default}
</style></head><body>
<header><span class="dot" id="live"></span><h1 id="title">W1 Camera</h1><span class="muted" id="ip"></span>
 <span style="margin-left:auto" class="muted" id="clock"></span></header>
<div id="theater"><div class="twrap">
  <span id="theatermount"></span>
  <div class="tbar">
   <button onclick="fs('snap')" title="Full screen">⛶ Full screen</button>
   <span style="margin-left:auto"></span>
   <button class="tbtn" onclick="theater()">⤡ Exit theater</button>
  </div>
</div></div>
<main>
 <div>
  <div class="card"><h2>Live</h2>
   <span id="snaphome"><img id="snap" alt="snapshot" onclick="openTheater()" title="click for theater view"></span>
   <div class="row" style="margin-top:10px">
    <button id="livebtn" onclick="toggleLive()">▶ Live</button>
    <button class="tbtn" id="theaterbtn" onclick="theater()" title="Expand across the top of the page">⤢ Theater</button>
    <button onclick="fs('snap')" title="Full screen">⛶</button>
    <button onclick="snap()">⟳ Refresh</button>
    <label><input type="checkbox" id="auto" checked> auto</label>
    <span style="margin-left:auto"></span>
    <input type="number" id="recsecs" value="10" min="1" max="300" style="width:70px"> s
    <button onclick="record()">● Record clip</button>
   </div>
   <div class="muted" id="recmsg"></div>
  </div>
  <div class="card" style="margin-top:16px"><h2>Recordings</h2>
   <video id="player" controls playsinline style="display:none;width:100%;border-radius:8px;background:#000;margin-bottom:8px"></video>
   <div class="row" style="margin-bottom:8px">
    <button id="clipmodalbtn" onclick="clipToModal()" title="Open this clip in a focused overlay" style="display:none">⤢ Modal</button>
    <span class="muted" id="playmsg"></span>
   </div>
   <table id="recs"><tbody></tbody></table>
  </div>
  <div class="card" style="margin-top:16px"><h2>Motion monitor</h2>
   <div id="motionbanner"></div>
   <div class="row">
    <button id="monbtn" onclick="toggleMon()">● Start monitoring</button>
    <label><input type="checkbox" id="monrec"> auto-record</label>
    <label>sensitivity
     <select id="monsens"><option value="low">low</option><option value="medium" selected>medium</option><option value="high">high</option></select></label>
   </div>
   <div class="muted" id="monstat" style="margin-top:6px"></div>
   <table id="motion" style="margin-top:10px"><tbody></tbody></table>
  </div>
 </div>
 <div>
  <div class="card"><h2>Status</h2><div class="grid" id="status"></div></div>
  <div class="card" style="margin-top:16px"><h2>Controls</h2>
   <div class="row" id="toggles"></div>
   <div class="row" style="margin-top:10px">
    <label>Night vision
     <select id="nv" onchange="setv('nightvision', this.value)">
      <option value="auto">auto</option><option value="ir_mode">IR</option><option value="color_mode">full color</option></select></label>
    <span class="muted" title="This unit's firmware ignores night-vision mode changes — it runs auto only.">ⓘ auto-only</span>
    <label style="margin-left:10px">Sensitivity
     <select id="msens" onchange="setv('motion_sensitivity', this.value)">
      <option value="0">low</option><option value="1">medium</option><option value="2">high</option></select></label>
    <label style="margin-left:10px">Record
     <select id="rmode" onchange="setv('record_mode', this.value)">
      <option value="1">event</option><option value="2">continuous</option></select></label>
   </div>
   <div class="row" style="margin-top:10px">
    <label>Speaker <input type="range" id="vol" min="1" max="100" onchange="setv('volume', this.value)"><span id="volv" class="muted"></span></label>
    <label style="margin-left:14px">Siren vol <input type="range" id="svol" min="0" max="100" onchange="setv('siren_volume', this.value)"><span id="svolv" class="muted"></span></label>
   </div>
   <details class="adv" style="margin-top:12px"><summary>Advanced</summary>
    <div class="row" id="advtoggles" style="margin-top:10px"></div>
    <div class="row" style="margin-top:10px">
     <label>Auto-delete clips
      <select id="adel" onchange="setv('auto_delete_day', this.value)">
       <option value="-1">off</option><option value="7">7 days</option><option value="30">30 days</option><option value="60">60 days</option></select></label>
     <span class="muted" id="sdinfo" style="margin-left:14px"></span>
    </div>
    <div class="danger">
     <span class="muted">Danger zone</span>
     <div class="row" style="margin-top:6px">
      <button class="dz" onclick="reboot()">⟲ Reboot camera</button>
      <button class="dz" onclick="formatSd()">⌫ Format SD card</button>
     </div>
    </div>
   </details>
  </div>
  <div class="card" style="margin-top:16px"><h2>Audit log</h2>
   <table id="audit"><thead><tr><th>time</th><th>src</th><th>command</th><th>result</th></tr></thead><tbody></tbody></table>
  </div>
 </div>
</main>
<div id="modal" onclick="if(event.target.id==='modal')closeModal()">
 <div class="modal-box">
  <button class="modal-x" onclick="closeModal()">✕</button>
  <button class="modal-fs" onclick="modalFs()" title="Full screen">⛶ Full screen</button>
  <img id="modalimg" alt="snapshot">
  <video id="modalvid" controls playsinline style="display:none"></video>
  <div class="modal-cap"><span id="modalcap"></span><span id="modalclip"></span></div>
 </div>
</div>
<script>
const TOGGLES=[["privacy","Privacy"],["mic","Mic"],["led","LED"],["flip","Flip"],["motion","Motion"],
 ["recording","Record"],["siren","Siren"],["humanoid_filter","Human only"],["object_outline","Outline"],["rtsp_enabled","Local RTSP"]];
const ADV_TOGGLES=[["osd","Timestamp"],["motion_zones","Motion zones"],["pet_detection","AI pet"],["vehicle_detection","AI vehicle"]];
let S={};
function isOn(k){if(k==='rtsp_enabled')return S.rtsp_enabled===true;if(k==='osd')return S.osd==='1'||S.osd===1;return S[k]===true}
function renderToggles(id,list){const t=document.getElementById(id);t.innerHTML='';
 for(const [k,lbl] of list){const on=isOn(k);
  t.innerHTML+=`<button class="${on?'on':''}" onclick="toggle('${k}',${!on})">${lbl}: ${on?'on':'off'}</button>`}}
async function j(u,o){const r=await fetch(u,o);return r.json()}
async function jpost(u,b){return j(u,{method:'POST',headers:{'Content-Type':'application/json','X-W1-Actor':'dashboard'},body:JSON.stringify(b)})}
function fmt(v){return v===true?"on":v===false?"off":(v==null?"—":v)}
function actor(s){
 if(s==='web')return '<span class="who-human">you</span>';
 if(s==='mcp')return '<span class="who-agent">agent</span> <span class="muted">mcp</span>';
 if(s==='api')return '<span class="who-agent">agent</span> <span class="muted">api</span>';
 if(s==='system')return '<span class="who-system">motion</span>';
 return s||'';}
async function load(){
 try{S=await j('/api/status')}catch(e){document.getElementById('live').className='dot off';return}
 document.getElementById('live').className='dot on';
 document.getElementById('title').textContent=S.label||S.camera||'W1 Camera';
 document.getElementById('ip').textContent=S.ip||'';
 const g=document.getElementById('status');g.innerHTML='';
 for(const [k,lbl] of [["privacy","Privacy"],["nightvision","Night vision"],["motion","Motion detect"],
   ["recording","Recording"],["siren","Siren"],["volume","Volume"],["led","Status LED"],["flip","Flip"],
   ["rtsp_enabled","Local RTSP"]]){
   g.innerHTML+=`<b>${lbl}</b><span>${fmt(S[k])}</span>`}
 renderToggles('toggles',TOGGLES);
 renderToggles('advtoggles',ADV_TOGGLES);
 const set=(id,v)=>{const e=document.getElementById(id);if(e)e.value=v};
 set('nv',S.nightvision||'auto');
 set('msens',S.motion_sensitivity??'1');
 set('rmode',S.record_mode??'1');
 set('adel',String(S.auto_delete_day??-1));
 set('vol',S.volume||50);document.getElementById('volv').textContent=(S.volume||'')+'%';
 set('svol',S.siren_volume??0);document.getElementById('svolv').textContent=(S.siren_volume??0)+'%';
 const sd=S.sd||{};document.getElementById('sdinfo').textContent=sd.total_gb?`SD: ${sd.free_gb} GB free of ${sd.total_gb} GB`:'SD: n/a';
}
async function toggle(k,val){
 if(k==='rtsp_enabled'){await jpost('/api/rtsp',{enable:val})}
 else if(k==='osd'){await setv('osd',val?'1':'0')}
 else{await setv(k,val?'on':'off')}
 load()}
async function setv(setting,value){await jpost('/api/set',{setting,value});load();loadAudit()}
async function reboot(){if(!confirm('Reboot the camera now? It will go offline for ~30 seconds.'))return;
 await setv('reboot','on');alert('Reboot command sent.')}
async function formatSd(){if(!confirm('FORMAT the SD card? This permanently ERASES all footage on the card and cannot be undone.'))return;
 if(!confirm('Really format? All recordings on the SD card will be erased.'))return;
 await setv('format_sd','on');alert('Format command sent.')}
let LIVE=false;
function snap(){if(LIVE)return;document.getElementById('snap').src='/api/snapshot?t='+Date.now()}
function toggleLive(){
 LIVE=!LIVE;
 const img=document.getElementById('snap'),b=document.getElementById('livebtn'),auto=document.getElementById('auto');
 if(LIVE){b.textContent='■ Stop live';b.classList.add('on');auto.disabled=true;img.src='/api/stream?t='+Date.now()}
 else{b.textContent='▶ Live';b.classList.remove('on');auto.disabled=false;img.src='/api/snapshot?t='+Date.now()}
}
async function record(){
 const s=document.getElementById('recsecs').value; const m=document.getElementById('recmsg');
 m.textContent='recording '+s+'s…';
 try{const r=await jpost('/api/record',{seconds:+s});
   m.textContent=r.error?('error: '+r.error):('saved '+r.file+' ('+Math.round(r.size/1024)+' KB)')}
 catch(e){m.textContent='error'}
 loadRecs();loadAudit()}
async function loadAudit(){const a=await j('/api/audit');const b=document.querySelector('#audit tbody');b.innerHTML='';
 for(const e of a){b.innerHTML+=`<tr><td>${(e.ts||'').replace('T',' ').slice(5)}</td><td>${actor(e.source)}</td>`+
   `<td>${e.tool} ${e.args&&Object.keys(e.args).length?JSON.stringify(e.args):''}</td>`+
   `<td class="${e.ok?'ok':'bad'}">${(e.result||'').slice(0,60)}</td></tr>`}}
let CURCLIP='';
function play(name){
 CURCLIP=name;
 const v=document.getElementById('player'),m=document.getElementById('playmsg');
 document.getElementById('clipmodalbtn').style.display='';
 m.textContent='loading '+name+' (transcoding to MP4 on first play)…';
 v.style.display='block';v.src='/recordings/'+encodeURIComponent(name)+'/play.mp4';
 v.onloadeddata=()=>{m.textContent='▶ '+name};
 v.onerror=()=>{m.textContent='could not play '+name+' — try the ⬇ download';};
 v.play().catch(()=>{});v.scrollIntoView({behavior:'smooth',block:'nearest'});}
function clipToModal(){if(CURCLIP)openClip(CURCLIP)}
function openClip(name){
 const v=document.getElementById('modalvid'),img=document.getElementById('modalimg');
 img.style.display='none';img.src='';
 v.style.display='block';v.src='/recordings/'+encodeURIComponent(name)+'/play.mp4';
 document.getElementById('modalcap').textContent=name;
 document.getElementById('modalclip').innerHTML=`<a href="/recordings/${encodeURIComponent(name)}">⬇ download .mkv</a>`;
 document.getElementById('modal').classList.add('show');
 v.play().catch(()=>{});}
function modalFs(){const v=document.getElementById('modalvid');fs(v.style.display!=='none'?'modalvid':'modalimg')}
async function loadRecs(){const r=await j('/api/recordings');const b=document.querySelector('#recs tbody');b.innerHTML='';
 if(!r.length){b.innerHTML='<tr><td class="muted">none yet</td></tr>';return}
 for(const f of r){b.innerHTML+=`<tr><td>${f.name}</td>`+
   `<td class="muted">${Math.round(f.size/1024)} KB</td><td class="muted">${(f.mtime||'').replace('T',' ').slice(5)}</td>`+
   `<td><button onclick="play('${f.name}')">▶ Play</button> <a href="/recordings/${encodeURIComponent(f.name)}" title="download original .mkv">⬇</a></td></tr>`}}
let MON=false,_lastMotion=null,_bt=null;
function flashBanner(msg){const el=document.getElementById('motionbanner');el.textContent='⚠ '+msg;el.style.display='block';clearTimeout(_bt);_bt=setTimeout(()=>{el.style.display='none'},8000)}
async function loadMotion(){let m;try{m=await j('/api/motion')}catch(e){return}
 MON=m.running;const b=document.getElementById('monbtn');
 b.textContent=MON?'■ Stop monitoring':'● Start monitoring';b.classList.toggle('on',MON);
 document.getElementById('monstat').textContent=MON?('watching · last score '+(m.last_score??0)):(m.error?('stopped: '+m.error):'off');
 const evs=m.events||[];
 if(evs.length){const latest=evs[0].ts;
  if(_lastMotion&&latest!==_lastMotion&&MON)flashBanner('Motion detected at '+latest.replace('T',' ').slice(11));
  _lastMotion=latest}
 document.querySelector('#motion tbody').innerHTML=evs.length?evs.map(e=>{
  const ca=(e.clip&&!String(e.clip).startsWith('error'))?`'${e.clip}'`:'null';
  const thumb=e.thumb?`<img class="mthumb" src="/motion/${e.thumb}" title="click to enlarge" onclick="openMotion('${e.thumb}','${e.ts}',${e.score},${ca})">`:'';
  const clip=e.clip?(String(e.clip).startsWith('error')?`<span class="bad">no clip</span>`:`<button onclick="play('${e.clip}')">▶</button> <a href="/recordings/${encodeURIComponent(e.clip)}">⬇</a>`):'';
  return `<tr><td>${thumb}</td><td>${(e.ts||'').replace('T',' ').slice(11)}<div class="muted">score ${e.score}</div></td><td>${clip}</td></tr>`;
 }).join(''):'<tr><td class="muted">no events yet</td></tr>'}
async function toggleMon(){
 const body=MON?{enable:false}:{enable:true,auto_record:document.getElementById('monrec').checked,sensitivity:document.getElementById('monsens').value};
 await jpost('/api/motion',body);
 loadMotion();loadAudit()}
function openMotion(thumb,ts,score,clip){
 const v=document.getElementById('modalvid'),img=document.getElementById('modalimg');
 v.pause();v.removeAttribute('src');v.style.display='none';
 img.style.display='';img.src='/motion/'+thumb;
 document.getElementById('modalcap').textContent=(ts||'').replace('T',' ')+'  ·  motion score '+score;
 document.getElementById('modalclip').innerHTML=clip?`<button onclick="openClip('${clip}')">▶ Play clip here</button> <a href="/recordings/${encodeURIComponent(clip)}">⬇ download</a>`:'';
 document.getElementById('modal').classList.add('show')}
function closeModal(){document.getElementById('modal').classList.remove('show');
 const img=document.getElementById('modalimg'),v=document.getElementById('modalvid');
 img.src='';img.style.display='';
 v.pause();v.removeAttribute('src');v.load();v.style.display='none'}
function fs(id){const el=document.getElementById(id);
 if(document.fullscreenElement){document.exitFullscreen()}
 else if(el.requestFullscreen){el.requestFullscreen()}
 else if(el.webkitRequestFullscreen){el.webkitRequestFullscreen()}}
function openTheater(){if(!document.getElementById('theater').classList.contains('show'))theater()}
function theater(){
 const t=document.getElementById('theater'),snap=document.getElementById('snap'),btn=document.getElementById('theaterbtn');
 if(t.classList.contains('show')){
  document.getElementById('snaphome').appendChild(snap);
  t.classList.remove('show');btn.classList.remove('on');btn.textContent='⤢ Theater';
 }else{
  document.getElementById('theatermount').appendChild(snap);
  t.classList.add('show');btn.classList.add('on');btn.textContent='⤡ Exit theater';
  window.scrollTo({top:0,behavior:'smooth'});
 }}
document.addEventListener('keydown',e=>{if(e.key!=='Escape')return;
 if(document.getElementById('modal').classList.contains('show'))closeModal();
 else if(document.getElementById('theater').classList.contains('show'))theater();});
function tick(){document.getElementById('clock').textContent=new Date().toLocaleTimeString()}
snap();load();loadAudit();loadRecs();loadMotion();tick();
setInterval(tick,1000);
setInterval(()=>{if(document.getElementById('auto').checked)snap()},12000);
setInterval(load,15000);setInterval(loadAudit,8000);setInterval(loadMotion,5000);
</script></body></html>"""


@app.get("/")
def index():
    return PAGE


@app.get("/api/status")
def api_status():
    try:
        return jsonify(core.status())
    except Exception as e:  # noqa: BLE001
        return jsonify({"error": str(e)}), 500


@app.get("/api/snapshot")
def api_snapshot():
    try:
        return Response(core.snapshot_bytes(), mimetype="image/jpeg")
    except Exception as e:  # noqa: BLE001
        return str(e), 500


@app.get("/api/stream")
def api_stream():
    """Live MJPEG stream (multipart/x-mixed-replace) — plays in a plain <img>."""
    core.write_audit("camera_stream", {}, True, "live stream opened", _source())
    return Response(
        core.mjpeg_stream(),
        mimetype="multipart/x-mixed-replace; boundary=w1frame",
        headers={"Cache-Control": "no-cache, no-store", "Connection": "close"},
    )


def _body():
    return request.get_json(silent=True) or request.form


def _source():
    """Who made this HTTP call: 'web' = the dashboard UI (a human clicking),
    'api' = a direct API caller (the connected agent / a script)."""
    return "web" if request.headers.get("X-W1-Actor") == "dashboard" else "api"


@app.post("/api/set")
def api_set():
    b = _body()
    setting, value = b.get("setting"), b.get("value")
    try:
        v, ok = core.set_setting(setting, value)
        core.write_audit("camera_set", {"setting": setting, "value": value}, True, f"set {setting} -> {v}", _source())
        return jsonify({"ok": ok, "setting": setting, "value": v})
    except Exception as e:  # noqa: BLE001
        core.write_audit("camera_set", {"setting": setting, "value": value}, False, f"ERROR: {e}", _source())
        return jsonify({"error": str(e)}), 400


@app.post("/api/rtsp")
def api_rtsp():
    en = str(_body().get("enable")).strip().lower() in ("1", "true", "on", "yes")
    on, url = core.set_rtsp(en)
    core.write_audit("camera_rtsp", {"enable": en}, True, f"rtsp {'on' if on else 'off'}", _source())
    return jsonify({"enabled": on, "url": url})


@app.post("/api/record")
def api_record():
    secs = int(_body().get("seconds") or 10)
    try:
        path, size = core.record_clip(secs)
        core.write_audit("camera_record", {"seconds": secs}, True, f"{os.path.basename(path)} ({size // 1024} KB)", _source())
        return jsonify({"file": os.path.basename(path), "size": size})
    except Exception as e:  # noqa: BLE001
        core.write_audit("camera_record", {"seconds": secs}, False, f"ERROR: {e}", _source())
        return jsonify({"error": str(e)}), 500


@app.get("/api/audit")
def api_audit():
    return jsonify(core.read_audit(100))


@app.get("/api/recordings")
def api_recordings():
    return jsonify(core.recordings())


@app.get("/api/motion")
def api_motion():
    return jsonify(monitor.state())


@app.post("/api/motion")
def api_motion_set():
    b = _body()
    on = str(b.get("enable")).strip().lower() in ("1", "true", "on", "yes")
    if on:
        monitor.start(
            auto_record=str(b.get("auto_record")).strip().lower() in ("1", "true", "on", "yes"),
            sensitivity=b.get("sensitivity", "medium"),
        )
        core.write_audit("motion_monitor",
                         {"auto_record": monitor.auto_record, "sensitivity": monitor.sensitivity},
                         True, "monitoring started", _source())
    else:
        monitor.stop()
        core.write_audit("motion_monitor", {}, True, "monitoring stopped", _source())
    return jsonify(monitor.state())


@app.get("/motion/<path:name>")
def motion_thumb(name):
    p = os.path.join(MOTIONDIR, os.path.basename(name))
    if not os.path.isfile(p):
        abort(404)
    return send_file(p, mimetype="image/jpeg")


@app.get("/recordings/<path:name>")
def get_recording(name):
    """Download the original HEVC .mkv (archival quality)."""
    p = os.path.join(core.RECDIR, os.path.basename(name))
    if not os.path.isfile(p):
        abort(404)
    return send_file(p, as_attachment=True, download_name=os.path.basename(name))


@app.get("/recordings/<path:name>/play.mp4")
def play_recording(name):
    """Browser-playable H.264/AAC MP4 (transcoded on demand, cached)."""
    try:
        mp4 = _playable(name)
    except Exception as e:  # noqa: BLE001
        return str(e), 500
    if not mp4:
        abort(404)
    return send_file(mp4, mimetype="video/mp4", conditional=True)


if __name__ == "__main__":
    app.run(
        host=os.environ.get("W1_WEB_HOST", "127.0.0.1"),
        port=int(os.environ.get("W1_WEB_PORT", "8099")),
        threaded=True,
    )
