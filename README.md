# baseus-w1

Local, cloud-free access to **Baseus Security PrimeSentinel W1** (Tuya-platform) cameras from
Linux — stream, control, record, and co-work on the video with an AI assistant, all over your LAN.

![Architecture: the camera's local RTSP and LAN control feed an MCP server, a web dashboard, and any RTSP player — the Baseus/Tuya cloud and the phone app are bypassed](docs/img/architecture.svg)

## What it does
- **Live video, no cloud.** The W1 has a built-in local RTSP server (datapoint 250). Enable it and
  the camera serves `rtsp://<ip>:8554/axstream0` (HEVC 4K) — standard RTSP, plays anywhere.
- **Authenticated RTSP.** The camera's own RTSP auth is non-functional (a wrong password still
  streams), so a MediaMTX proxy serves the stream with *enforced* auth, pulling the camera
  on-demand so its own port is only open while watched. See [`docs/rtsp-auth.md`](docs/rtsp-auth.md).
- **Local control.** Read/write the camera's datapoints (privacy, night vision, siren, recording,
  volume, status LED…) over the LAN with the device `local_key` (tinytuya, port 6668).
- **MCP server** (`w1_mcp.py`) — lets an MCP client such as Claude *see through* and operate the
  camera: `camera_snapshot`, `camera_record`, `camera_status`, `camera_set`, `camera_rtsp`,
  `list_cameras`. See [`docs/mcp.md`](docs/mcp.md).
- **Web dashboard** (`w1_web.py`) — a live view (snapshot or a true **MJPEG live stream** that plays
  in any browser), full camera controls (privacy, mic, motion sensitivity, record mode,
  human/pet/vehicle detection, siren, volume, SD card info — plus reboot and format behind a guarded
  Advanced panel), recordings with **in-browser playback** (archived as HEVC `.mkv`, transcoded to
  H.264 MP4 on demand for Chrome/Firefox), and the shared command audit log. Served on
  `http://localhost:8099`.
- **Local motion monitoring** — the dashboard watches the stream itself (frame differencing) and, on
  motion, flashes an alert, logs the event with a thumbnail, and can auto-record a clip — all with no
  cloud and no phone app.

![The web dashboard: live view, camera status, control toggles, recordings with inline playback, and the MCP/web command audit log](docs/img/dashboard.png)

> The live panel above is a placeholder — the real view is whatever your camera sees.

## Layout
| path | what |
|---|---|
| `w1_core.py` | shared local-camera logic (tinytuya + ffmpeg); one implementation, one audit log |
| `w1_mcp.py` | MCP server (thin wrapper over the core) |
| `w1_web.py` | Flask dashboard |
| `scripts/tuya_cloud.py` | one-time: fetch the device `local_key` from a Tuya IoT cloud project |
| `scripts/lan_control.py` | CLI for datapoints + the local RTSP toggle |
| `scripts/ble_*.py` | read-only BLE characterization (toward from-Linux pairing) |
| `scripts/w1_source.sh`, `scripts/*.service` | MediaMTX on-demand source + systemd units |
| `docs/` | characterization, the one-time cloud/key setup, RTSP auth, MCP, LAN control |

## Setup (summary)
1. **One-time key fetch.** Get the camera's `local_key` with `scripts/tuya_cloud.py devices` — needs
   a free Tuya IoT cloud project linked to your Smart Life account (see
   [`docs/phase1-token-audit.md`](docs/phase1-token-audit.md)). Put it in `cameras.json`
   (template: `cameras.example.json`).
2. **Install.** `ffmpeg`, [MediaMTX](https://github.com/bluenviron/mediamtx), and a venv with
   `tinytuya flask "mcp[cli]<2"` (plus `bleak` for the BLE tooling).
3. **Run.** Install the `scripts/*.service` systemd user units (RTSP proxy + dashboard), and add
   `w1_mcp.py` to your MCP client.

Credentials live only in `~/.local/share/baseus-w1/cameras.json` (mode 600) — never in the repo.

## Security notes
The MCP server and dashboard grab frames locally and expose nothing to the network themselves. The
authenticated RTSP proxy enforces a password; the camera's own `:8554` is only open on-demand. For
zero camera exposure even while viewing, isolate the camera at your router.

## Status
Streaming, local control, recording, the MCP server and the dashboard all work. A from-Linux BLE
pairing layer (onboard a factory-reset W1 without the phone) is in progress — see `docs/`.

🤖 Built with [Claude Code](https://claude.com/claude-code).
