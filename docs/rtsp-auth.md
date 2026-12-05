# Authenticated RTSP (MediaMTX proxy)

The W1's **own** RTSP auth is non-functional: setting a username/password on DP 250 is
accepted and stored but **not enforced** — a *wrong* password still streams (verified).
So to view the live stream with real authentication we run a small proxy on the tablet.

## How it works
MediaMTX (v1.22.1, installed at `~/.local/share/baseus-w1/mediamtx/`) listens on **:8555**
and serves path **`/w1`** with enforced internal auth. It pulls the camera **on demand**:
when a reader connects, MediaMTX runs `scripts/w1_source.sh`, which enables the camera's
RTSP (DP 250), relays it in with `ffmpeg -c copy`, and — when the last viewer leaves —
turns the camera's RTSP back **off** (verified: the camera's own port closes ~1 s later).
So the camera's unauthenticated port is only open while something is actively watching.

Config `~/.local/share/baseus-w1/mediamtx/mediamtx.yml` (mode 600): RTMP/HLS/WebRTC/SRT/MoQ
all disabled; only the `w1cam` user may *read* `/w1`; *publish* is restricted to localhost.

## Use it
```
rtsp://w1cam:<password>@<tablet-ip>:8555/w1      # e.g. 192.168.1.103
```
Credentials live in `~/.local/share/baseus-w1/cameras.json` (`rtsp_user` / `rtsp_pass`).
Enforcement verified: **no creds → 401, wrong password → 401, correct creds → 4K stream.**

## Service
Runs as a systemd **user** service (enabled, user lingering on, auto-restart):
```
systemctl --user status baseus-w1-rtsp     # or: restart | stop
```
The unit is `scripts/baseus-w1-rtsp.service` (installed at `~/.config/systemd/user/`).

## Security posture
- The proxy enforces auth; the camera's own `:8554` is open only on demand and auto-closes.
- For **zero** camera exposure even during viewing, also isolate the camera at the router
  (VLAN, or firewall its `:8554` so only the tablet can reach it) — a network-level step
  outside this project.
