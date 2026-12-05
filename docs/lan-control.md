# Local (LAN) control of the W1 — verified

Date: 2026-12-04. Tool: `scripts/lan_control.py` (tinytuya), using the `local_key`
pulled from the cloud in Phase 1. Talks directly to the camera on port 6668, **no cloud**.

- Camera at `192.168.1.91`, **Tuya protocol 3.5**.
- **Verified:** read the full live DPS, and wrote DP `101` (status LED) off→on with
  read-back confirmation. Full local read + write control works with the local key.

## Datapoint map (LAN index → meaning)
Indices read live; meanings matched against the Phase 1 cloud status codes (101 confirmed
by the toggle test; others inferred from the code list — firm up from the cloud
`specifications` API before relying on a specific write):

| DP | meaning | type / example |
|---|---|---|
| 101 | status indicator LED | bool (confirmed) |
| 103 | image flip | bool |
| 105 | privacy mode | bool |
| 106 | motion sensitivity | enum "1" |
| 109 | SD storage total\|used\|free (KB) | string |
| 110 | SD status | int |
| 117 | SD format state | int |
| 124 | night-vision mode | enum "auto" |
| 134 | motion detection switch | bool |
| 150 | record switch | bool |
| 151 | record mode | enum "1" |
| 159 | siren switch | bool |
| 160 | device volume | int (80) |
| 162 | device restart | bool (action) |
| 170 | (motion/alarm?) | bool |
| 195 | (?) | int (90) |
| 232 | device info | `{"ssid","mac","sn"}` |
| 241 | features | `{wifi_enhance, mic_switch, pre_record, time_format, log_upload}` |
| 247 | AI detection | `{vehicle_detection, pet_detection}` |
| 250 | **stream/RTSP config?** | `{"enabled":false,"url":"","auth":{"enabled":false,"username":"","password":""}}` |

## DP 250 = built-in local RTSP server — CONFIRMED (the big no-cloud win)
Setting DP `250` to `{"enabled":true,...}` over the LAN makes the camera **serve its own RTSP
stream** and fills in the url:
- URL: **`rtsp://192.168.1.91:8554/axstream0`** (`ax` = the Axera AX620Q SDK). Port **8554** opens
  on enable and closes on disable. Only `axstream0` exists (no `/axstream1` sub-stream → 404).
- Stream: **HEVC Main 3840x2160 @ 15 fps** + PCMA audio. Standard RTSP — ffmpeg/VLC decode it with
  **no patch** (unlike the cloud WebRTC path). Verified by grabbing a 4K frame.
- `auth.enabled:false` serves without credentials; set `auth.enabled:true` + username/password to
  require them.

Toggle it with `scripts/lan_control.py rtsp on|off|status`. This is a **fully cloud-free streaming
path**: after the one-time local_key fetch (Phase 1), enabling RTSP and viewing it are 100% local
(no Baseus app, no Tuya cloud, no tuya-ipc-terminal). It supersedes the Phase-1 streaming approach
for an already-paired camera, and is the ideal source for the MCP app.
Note: some Tuya cameras turn this off after a reboot — re-assert `rtsp on` if the stream disappears.
