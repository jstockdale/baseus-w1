#!/usr/bin/env python3
"""Local web dashboard for the Baseus W1 — status, live snapshot, controls,
the MCP/web audit log, and recordings. Served on localhost by default (no auth);
set W1_WEB_HOST=0.0.0.0 to expose on the LAN (add your own auth/firewall first).

All actions go through w1_core (the same code the MCP server uses) and are written
to the shared audit log with source="web".
"""
import os
import subprocess

from flask import Flask, Response, abort, jsonify, request, send_file

import w1_core as core

app = Flask(__name__)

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
 img#snap{width:100%;border-radius:8px;background:#000;display:block;aspect-ratio:16/9;object-fit:cover}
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
 a{color:#60a5fa}
 .muted{color:#6b7280;font-size:12px}
</style></head><body>
<header><span class="dot" id="live"></span><h1 id="title">W1 Camera</h1><span class="muted" id="ip"></span>
 <span style="margin-left:auto" class="muted" id="clock"></span></header>
<main>
 <div>
  <div class="card"><h2>Live</h2>
   <img id="snap" alt="snapshot">
   <div class="row" style="margin-top:10px">
    <button id="livebtn" onclick="toggleLive()">▶ Live</button>
    <button onclick="snap()">⟳ Refresh</button>
    <label><input type="checkbox" id="auto" checked> auto</label>
    <span style="margin-left:auto"></span>
    <input type="number" id="recsecs" value="10" min="1" max="300" style="width:70px"> s
    <button onclick="record()">● Record clip</button>
   </div>
   <div class="muted" id="recmsg"></div>
  </div>
  <div class="card" style="margin-top:16px"><h2>Recordings</h2>
   <video id="player" controls playsinline style="display:none;width:100%;border-radius:8px;background:#000;margin-bottom:10px"></video>
   <div class="muted" id="playmsg" style="margin-bottom:8px"></div>
   <table id="recs"><tbody></tbody></table>
  </div>
 </div>
 <div>
  <div class="card"><h2>Status</h2><div class="grid" id="status"></div></div>
  <div class="card" style="margin-top:16px"><h2>Controls</h2>
   <div class="row" id="toggles"></div>
   <div class="row" style="margin-top:10px">
    <span>Night vision:</span>
    <select id="nv" onchange="setv('nightvision', this.value)">
     <option>auto</option><option>ir_mode</option><option>color_mode</option></select>
    <span style="margin-left:14px">Volume:</span>
    <input type="range" id="vol" min="1" max="100" onchange="setv('volume', this.value)">
    <span id="volv" class="muted"></span>
   </div>
  </div>
  <div class="card" style="margin-top:16px"><h2>Audit log</h2>
   <table id="audit"><thead><tr><th>time</th><th>src</th><th>command</th><th>result</th></tr></thead><tbody></tbody></table>
  </div>
 </div>
</main>
<script>
const TOGGLES=[["privacy","Privacy"],["led","LED"],["flip","Flip"],["motion","Motion"],
 ["recording","Record"],["siren","Siren"],["rtsp_enabled","Local RTSP"]];
let S={};
async function j(u,o){const r=await fetch(u,o);return r.json()}
function fmt(v){return v===true?"on":v===false?"off":(v==null?"—":v)}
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
 const t=document.getElementById('toggles');t.innerHTML='';
 for(const [k,lbl] of TOGGLES){
   const on=S[k]===true; const api=(k==='rtsp_enabled')?'rtsp':'set'; const name=(k==='rtsp_enabled')?'':k;
   t.innerHTML+=`<button class="${on?'on':''}" onclick="toggle('${k}',${!on})">${lbl}: ${on?'on':'off'}</button>`}
 document.getElementById('nv').value=S.nightvision||'auto';
 document.getElementById('vol').value=S.volume||50;document.getElementById('volv').textContent=(S.volume||'')+'%';
}
async function toggle(k,val){
 if(k==='rtsp_enabled'){await j('/api/rtsp',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({enable:val})})}
 else{await setv(k,val?'on':'off')}
 load()}
async function setv(setting,value){await j('/api/set',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({setting,value})});load();loadAudit()}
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
 try{const r=await j('/api/record',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({seconds:+s})});
   m.textContent=r.error?('error: '+r.error):('saved '+r.file+' ('+Math.round(r.size/1024)+' KB)')}
 catch(e){m.textContent='error'}
 loadRecs();loadAudit()}
async function loadAudit(){const a=await j('/api/audit');const b=document.querySelector('#audit tbody');b.innerHTML='';
 for(const e of a){b.innerHTML+=`<tr><td>${(e.ts||'').replace('T',' ').slice(5)}</td><td class="src">${e.source||''}</td>`+
   `<td>${e.tool} ${e.args&&Object.keys(e.args).length?JSON.stringify(e.args):''}</td>`+
   `<td class="${e.ok?'ok':'bad'}">${(e.result||'').slice(0,60)}</td></tr>`}}
function play(name){
 const v=document.getElementById('player'),m=document.getElementById('playmsg');
 m.textContent='loading '+name+' (transcoding to MP4 on first play)…';
 v.style.display='block';v.src='/recordings/'+encodeURIComponent(name)+'/play.mp4';
 v.onloadeddata=()=>{m.textContent='▶ '+name};
 v.onerror=()=>{m.textContent='could not play '+name+' — try the ⬇ download';};
 v.play().catch(()=>{});v.scrollIntoView({behavior:'smooth',block:'nearest'});}
async function loadRecs(){const r=await j('/api/recordings');const b=document.querySelector('#recs tbody');b.innerHTML='';
 if(!r.length){b.innerHTML='<tr><td class="muted">none yet</td></tr>';return}
 for(const f of r){b.innerHTML+=`<tr><td>${f.name}</td>`+
   `<td class="muted">${Math.round(f.size/1024)} KB</td><td class="muted">${(f.mtime||'').replace('T',' ').slice(5)}</td>`+
   `<td><button onclick="play('${f.name}')">▶ Play</button> <a href="/recordings/${encodeURIComponent(f.name)}" title="download original .mkv">⬇</a></td></tr>`}}
function tick(){document.getElementById('clock').textContent=new Date().toLocaleTimeString()}
snap();load();loadAudit();loadRecs();tick();
setInterval(tick,1000);
setInterval(()=>{if(document.getElementById('auto').checked)snap()},12000);
setInterval(load,15000);setInterval(loadAudit,8000);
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
    core.write_audit("camera_stream", {}, True, "live stream opened", "web")
    return Response(
        core.mjpeg_stream(),
        mimetype="multipart/x-mixed-replace; boundary=w1frame",
        headers={"Cache-Control": "no-cache, no-store", "Connection": "close"},
    )


def _body():
    return request.get_json(silent=True) or request.form


@app.post("/api/set")
def api_set():
    b = _body()
    setting, value = b.get("setting"), b.get("value")
    try:
        v, ok = core.set_setting(setting, value)
        core.write_audit("camera_set", {"setting": setting, "value": value}, True, f"set {setting} -> {v}", "web")
        return jsonify({"ok": ok, "setting": setting, "value": v})
    except Exception as e:  # noqa: BLE001
        core.write_audit("camera_set", {"setting": setting, "value": value}, False, f"ERROR: {e}", "web")
        return jsonify({"error": str(e)}), 400


@app.post("/api/rtsp")
def api_rtsp():
    en = str(_body().get("enable")).strip().lower() in ("1", "true", "on", "yes")
    on, url = core.set_rtsp(en)
    core.write_audit("camera_rtsp", {"enable": en}, True, f"rtsp {'on' if on else 'off'}", "web")
    return jsonify({"enabled": on, "url": url})


@app.post("/api/record")
def api_record():
    secs = int(_body().get("seconds") or 10)
    try:
        path, size = core.record_clip(secs)
        core.write_audit("camera_record", {"seconds": secs}, True, f"{os.path.basename(path)} ({size // 1024} KB)", "web")
        return jsonify({"file": os.path.basename(path), "size": size})
    except Exception as e:  # noqa: BLE001
        core.write_audit("camera_record", {"seconds": secs}, False, f"ERROR: {e}", "web")
        return jsonify({"error": str(e)}), 500


@app.get("/api/audit")
def api_audit():
    return jsonify(core.read_audit(100))


@app.get("/api/recordings")
def api_recordings():
    return jsonify(core.recordings())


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
