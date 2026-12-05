#!/usr/bin/env python3
"""Shared local-camera logic for the Baseus W1 MCP server and web dashboard.

Everything here runs over the LAN: datapoint read/write via tinytuya (the device
local_key) and stills/clips via the camera's built-in local RTSP server + ffmpeg.
No cloud. Both w1_mcp.py and w1_web.py import this module so there is one
implementation and one audit log.
"""
import datetime
import json
import os
import socket
import subprocess
import tempfile
import time

import tinytuya

BASE = os.path.expanduser("~/.local/share/baseus-w1")
CONFIG = os.environ.get("W1_CAMERAS", os.path.join(BASE, "cameras.json"))
AUDIT = os.path.join(BASE, "audit.log")
RECDIR = os.path.join(BASE, "recordings")

# friendly setting name -> (datapoint index, type)
SETTINGS = {
    "privacy": ("105", bool),      # lens privacy
    "led": ("101", bool),          # status indicator LED
    "flip": ("103", bool),         # image flip
    "nightvision": ("124", str),   # auto | ir_mode | color_mode
    "motion": ("134", bool),       # motion detection
    "recording": ("150", bool),    # SD recording
    "siren": ("159", bool),        # siren
    "volume": ("160", int),        # 1..100
}
NIGHTVISION = ["auto", "ir_mode", "color_mode"]
RTSP_DP = "250"


def load_cameras():
    return {c["name"]: c for c in json.load(open(CONFIG))["cameras"]}


def write_audit(tool, args, ok, result, source="mcp"):
    try:
        rec = {
            "ts": datetime.datetime.now().isoformat(timespec="seconds"),
            "source": source, "tool": tool, "args": args, "ok": ok, "result": result,
        }
        with open(AUDIT, "a") as fh:
            fh.write(json.dumps(rec, default=str) + "\n")
    except Exception:
        pass


def read_audit(limit=100):
    if not os.path.exists(AUDIT):
        return []
    out = []
    for line in open(AUDIT).read().splitlines()[-limit:]:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return list(reversed(out))  # newest first


def pick(camera=""):
    cams = load_cameras()
    return camera if camera else next(iter(cams))


def _dev(camera=""):
    cams = load_cameras()
    c = cams[pick(camera)]
    d = tinytuya.Device(c["device_id"], c["ip"], c["local_key"])
    d.set_version(float(c.get("version", 3.5)))
    d.set_socketTimeout(5)
    return d, c


def rtsp_url(c):
    return f"rtsp://{c['ip']}:{c.get('rtsp_port', 8554)}/{c.get('rtsp_path', 'axstream0')}"


def _rtsp_cfg(d):
    cur = d.status().get("dps", {}).get(RTSP_DP)
    try:
        return json.loads(cur) if cur else {}
    except (ValueError, TypeError):
        return {}


def _ensure_rtsp(d, c):
    cfg = _rtsp_cfg(d)
    if not cfg.get("enabled"):
        cfg.setdefault("url", "")
        cfg.setdefault("auth", {"enabled": False, "username": "", "password": ""})
        cfg["enabled"] = True
        d.set_value(RTSP_DP, json.dumps(cfg))
    host, port = c["ip"], int(c.get("rtsp_port", 8554))
    for _ in range(20):
        s = socket.socket()
        s.settimeout(1)
        try:
            if s.connect_ex((host, port)) == 0:
                return
        finally:
            s.close()
        time.sleep(1)


def snapshot_bytes(camera=""):
    d, c = _dev(camera)
    _ensure_rtsp(d, c)
    url = rtsp_url(c)
    path = tempfile.mktemp(suffix=".jpg")
    try:
        last = ""
        for _ in range(2):
            try:
                subprocess.run(
                    ["ffmpeg", "-nostdin", "-loglevel", "error", "-rtsp_transport", "tcp",
                     "-i", url, "-frames:v", "1", "-q:v", "3", "-y", path],
                    timeout=70, check=True,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                with open(path, "rb") as fh:
                    return fh.read()
            except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as e:
                last = str(e)
                time.sleep(2)
        raise RuntimeError(f"snapshot failed from {url}: {last}")
    finally:
        if os.path.exists(path):
            os.unlink(path)


def mjpeg_stream(camera="", fps=8, height=720, boundary="w1frame"):
    """Yield a live multipart/x-mixed-replace MJPEG stream from the camera.

    ffmpeg decodes the camera's HEVC and re-encodes to motion-JPEG, which plays
    live in a plain <img> in every browser (Chrome + Firefox). The ffmpeg process
    is killed when the client disconnects (the generator is closed)."""
    d, c = _dev(camera)
    _ensure_rtsp(d, c)
    url = rtsp_url(c)
    p = subprocess.Popen(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-rtsp_transport", "tcp", "-i", url,
         "-an", "-vf", f"fps={fps},scale=-2:{height}", "-q:v", "6",
         "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
    )
    head = b"--" + boundary.encode() + b"\r\nContent-Type: image/jpeg\r\nContent-Length: "
    buf = b""
    try:
        while True:
            chunk = p.stdout.read(65536)
            if not chunk:
                break
            buf += chunk
            while True:
                soi = buf.find(b"\xff\xd8")
                eoi = buf.find(b"\xff\xd9", soi + 2) if soi != -1 else -1
                if soi == -1 or eoi == -1:
                    break
                frame = buf[soi:eoi + 2]
                buf = buf[eoi + 2:]
                yield head + str(len(frame)).encode() + b"\r\n\r\n" + frame + b"\r\n"
    finally:
        p.kill()
        p.wait()


def record_clip(seconds=10, camera=""):
    seconds = max(1, min(int(seconds), 300))
    d, c = _dev(camera)
    _ensure_rtsp(d, c)
    os.makedirs(RECDIR, exist_ok=True)
    path = os.path.join(RECDIR, f"{pick(camera)}-{time.strftime('%Y%m%d-%H%M%S')}.mkv")
    # Native RTSP timestamps are broken, so -t never stops ffmpeg; run live and
    # send a graceful "q" after the window to finalize the container.
    p = subprocess.Popen(
        ["ffmpeg", "-loglevel", "error", "-rtsp_transport", "tcp", "-i", rtsp_url(c),
         "-c", "copy", "-f", "matroska", path],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    time.sleep(seconds + 2)
    try:
        p.communicate(input=b"q", timeout=20)
    except subprocess.TimeoutExpired:
        p.terminate()
        p.wait()
    size = os.path.getsize(path) if os.path.exists(path) else 0
    if not size:
        raise RuntimeError("recording produced an empty file")
    return path, size


def status(camera=""):
    d, c = _dev(camera)
    dps = d.status().get("dps", {})
    cfg = _rtsp_cfg(d)
    return {
        "camera": pick(camera), "label": c.get("label", ""), "ip": c["ip"],
        "privacy": dps.get("105"), "led": dps.get("101"), "flip": dps.get("103"),
        "nightvision": dps.get("124"), "motion": dps.get("134"),
        "recording": dps.get("150"), "siren": dps.get("159"), "volume": dps.get("160"),
        "rtsp_enabled": bool(cfg.get("enabled")), "rtsp_url": rtsp_url(c),
    }


def set_setting(setting, value, camera=""):
    if setting not in SETTINGS:
        raise ValueError(f"unknown setting '{setting}'. known: {', '.join(SETTINGS)}")
    dp, typ = SETTINGS[setting]
    if typ is bool:
        v = str(value).strip().lower() in ("on", "true", "1", "yes")
    elif typ is int:
        v = int(value)
    else:
        v = value
    d, _ = _dev(camera)
    r = d.set_value(dp, v)
    return v, isinstance(r, dict)


def set_rtsp(enable, camera=""):
    d, c = _dev(camera)
    cfg = _rtsp_cfg(d)
    cfg.setdefault("url", "")
    cfg.setdefault("auth", {"enabled": False, "username": "", "password": ""})
    cfg["enabled"] = bool(enable)
    d.set_value(RTSP_DP, json.dumps(cfg))
    time.sleep(5)
    now = _rtsp_cfg(d)
    return bool(now.get("enabled")), now.get("url") or ""


def list_cameras():
    out = []
    for name, c in load_cameras().items():
        try:
            d = tinytuya.Device(c["device_id"], c["ip"], c["local_key"])
            d.set_version(float(c.get("version", 3.5)))
            d.set_socketTimeout(5)
            ok = "dps" in d.status()
        except Exception:
            ok = False
        out.append({"name": name, "label": c.get("label", name), "ip": c["ip"], "online": ok})
    return out


def recordings():
    if not os.path.isdir(RECDIR):
        return []
    out = []
    for f in sorted(os.listdir(RECDIR), reverse=True):
        p = os.path.join(RECDIR, f)
        if os.path.isfile(p):
            out.append({
                "name": f, "size": os.path.getsize(p),
                "mtime": datetime.datetime.fromtimestamp(os.path.getmtime(p)).isoformat(timespec="seconds"),
            })
    return out
