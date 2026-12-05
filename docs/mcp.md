# Baseus W1 MCP server

`w1_mcp.py` is a local [MCP](https://modelcontextprotocol.io) server that lets an MCP
client (e.g. Claude) **see through and operate the W1 cameras over the LAN — no cloud**.
It builds on the camera's built-in local RTSP server (datapoint 250) plus datapoint
read/write control (tinytuya + the device `local_key`).

## Tools
| tool | what it does |
|---|---|
| `list_cameras` | configured cameras + whether each responds on the LAN |
| `camera_snapshot(camera?)` | a live 4K still **image** (enables local RTSP if off; ~5 s) |
| `camera_record(seconds?, camera?)` | record a clip (1–300 s) to `~/.local/share/baseus-w1/recordings/<cam>-<ts>.mkv` (HEVC 4K + audio) |
| `camera_status(camera?)` | privacy, status LED, night vision, motion, recording, siren, volume, RTSP state |
| `camera_set(setting, value, camera?)` | set `privacy\|led\|flip\|nightvision\|motion\|recording\|siren\|volume` |
| `camera_rtsp(enable, camera?)` | turn the camera's built-in RTSP server on/off |

## Requirements
- The project venv `~/.local/share/baseus-w1/venv` (has `mcp`, `tinytuya`) and `ffmpeg` on PATH.
- Config `~/.local/share/baseus-w1/cameras.json` (see `cameras.example.json`): one entry per
  camera with `ip`, `device_id`, `local_key`, `version`, `rtsp_path`, `rtsp_port`. **Kept out of
  the repo** (it holds the local_key). Get the local_key with `scripts/tuya_cloud.py devices`.

## Run
```bash
~/.local/share/baseus-w1/venv/bin/python w1_mcp.py   # stdio MCP server
```

## Add to Claude
Project-scoped `.mcp.json` (already in this repo) wires it up for Claude Code sessions here:
```json
{"mcpServers":{"baseus-w1":{"command":"/home/ubuntu/.local/share/baseus-w1/venv/bin/python",
  "args":["/home/ubuntu/projects/baseus-w1/.claude/worktrees/baseus-w1-linux-pairing-c03519/w1_mcp.py"]}}}
```
or: `claude mcp add baseus-w1 -- ~/.local/share/baseus-w1/venv/bin/python <abs>/w1_mcp.py`.
For the desktop app, add the same block to its `mcpServers` config. Then ask Claude to take a
snapshot or check the camera, and co-work on what it sees.

## Notes
- `camera_snapshot` turns the local RTSP server on and **leaves it on** for fast repeat grabs; the
  stream is then unauthenticated on your LAN. Turn it off with `camera_rtsp(enable=false)`, or set
  `auth` credentials in the camera config. Some Tuya cameras drop RTSP after a reboot — a snapshot
  re-enables it.
- Snapshot latency is ~5 s (RTSP cold start waits for a keyframe). A future enhancement is a
  persistent background puller that keeps the latest frame ready for sub-second snapshots.
