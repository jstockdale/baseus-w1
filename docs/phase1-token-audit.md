# Phase 1 — Cloud linkage, pairing token, and issuance audit

Date: 2026-12-04. Tool: `scripts/tuya_cloud.py` (signed Tuya Cloud API client).
Creds in `~/.local/share/baseus-w1/tuya-cloud.env` (mode 600, outside the repo).

## Setup done
- Tuya IoT Open Platform cloud project `baseus-w1-pairing` (Western America / region `AZ`),
  dev method **Smart Home**, APIs: IoT Core, Authorization Token Management, Smart Home Basic.
- Smart Life account `<smart-life-account>` linked (automatic). Endpoint `openapi.tuyaus.com`.

## Linkage verified (bonus: local control unlocked)
`GET /v1.0/iot-01/associated-users/devices` returns the W1:
- `id` <device-id>, `uuid` <uuid>, `uid` **<account-uid>**
  (same uid tuya-ipc-terminal logged in as), `owner_id` <owner-id>, `category` sp,
  `product_id` 2vbyhnlcfcljbynb, `local_key` present (stored in the env file — enables
  tinytuya LAN control on port 6668), plus the full controllable DP list (indicator,
  flip, privacy, nightvision_mode, motion/record switches, siren, volume, device_restart…).

## Pairing token — Gate G1(a): PASS
`POST /v1.0/device/paring/token` (Smart Home path) works for our account.
- Body: `{uid, time_zone_id, paring_type: EZ|AP|BLE, home_id?, extension:{uuid} (BLE only)}`
- EZ token → `{region, token, secret, expire_time:300}`. SDK authToken = `region+token+secret`.
- **BLE token** (extension.uuid required) → additionally returns
  `extension.encrypt_key` (16-byte AES key) and `extension.random` (16-byte nonce), per mint,
  per uuid. Tokens are short-lived (expire_time 300) and one-shot.
- Poll result: `GET /v1.0/device/paring/tokens/{token}` → `{success:[{device_id,product_id,...}], failed:[...]}`.

## Audit: can we pair WITHOUT the cloud? — Gate G1(b): cloud-assisted = YES; no-cloud = OPEN
- **Pairing from Linux WITH our own Tuya cloud token is feasible**, phone-free and with no
  app-secret extraction: the cloud returns token+secret+encrypt_key+random for a uuid we read from
  the device's BLE advertisement. This is the green light for Phase 2/3.
- The BLE token's `encrypt_key`/`random` are the **BLE provisioning session-key material**; the
  cloud computes `encrypt_key` server-side for the uuid, i.e. rooted in the device's manufacturing
  `auth_key` that Tuya holds and that is not in the advertisement. So on the surface a fully
  no-cloud pairer looks blocked — but this is a **current-evidence verdict to revisit**, not a
  closed door.
- **Open no-cloud threads (test later):**
  1. BLE-native Tuya devices pair *locally with no cloud* via `FUN_SENDER_PAIR` accepting a
     client-chosen local_key (see `local-tuya-ble`). Test whether the W1 (a combo device) accepts a
     local pair + a local Wi-Fi network-config without a cloud token — and, if so, whether it then
     exposes anything useful locally (port 6668 / RTSP) despite not being cloud-bound.
  2. Custom firmware on the Axera AX620Q (the ultimate no-cloud path) — a separate, larger effort.

## Remaining unknown → Phase 2
Exact BLE wire protocol: how `encrypt_key`/`random`/`token`/`secret` drive the FD50 handshake and
how the Wi-Fi SSID/password + authToken are framed/encrypted. Resolve by capturing a real
phone↔camera pairing (nRF sniffer) and decompiling the Smart Life app's BLE provisioning module.
