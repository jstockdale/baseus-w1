#!/bin/bash
# MediaMTX runOnDemand source for the Baseus W1.
#
# When a reader connects to the authenticated MediaMTX path, MediaMTX runs this
# script. It enables the camera's built-in (unauthenticated) RTSP server, pulls
# that stream, and republishes it to MediaMTX, which serves it to readers WITH
# enforced auth. When the last reader leaves, MediaMTX terminates this script and
# the trap turns the camera's RTSP server back off — so the camera's own port is
# only open while something is actively watching.
#
# No credentials live here: the republish target is localhost, which the MediaMTX
# config allows without auth; readers authenticate against MediaMTX separately.
set -u
VENV=/home/ubuntu/.local/share/baseus-w1/venv/bin/python
LANCTL=/home/ubuntu/.local/share/baseus-w1/lan_control.py
CAM_IP=192.168.1.91
CAM="rtsp://${CAM_IP}:8554/axstream0"
OUT="rtsp://localhost:8555/${MTX_PATH:-w1}"
FFPID=""

cleanup() {
  [ -n "$FFPID" ] && kill "$FFPID" 2>/dev/null
  "$VENV" "$LANCTL" rtsp off >/dev/null 2>&1
}
trap cleanup INT TERM EXIT

# Enable the camera's RTSP server and wait for its port to come up.
"$VENV" "$LANCTL" rtsp on >/dev/null 2>&1
for _ in $(seq 1 20); do
  "$VENV" -c "import socket,sys;s=socket.socket();s.settimeout(1);sys.exit(0 if s.connect_ex(('${CAM_IP}',8554))==0 else 1)" && break
  sleep 1
done

# Pull the camera and republish to MediaMTX (copy, no re-encode).
ffmpeg -nostdin -loglevel error -rtsp_transport tcp -i "$CAM" \
  -c copy -f rtsp -rtsp_transport tcp "$OUT" &
FFPID=$!
wait "$FFPID"
