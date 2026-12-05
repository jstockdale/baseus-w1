# Tuya BLE provisioning protocol — what we know (Phase 2)

Transport, crypto and base command codes are derived from two MIT/vendor-open sources we can
reuse and cross-check:
- `Wheemer/local-tuya-ble` (`custom_components/tuya_ble/`) — a working BLE-native client (frame,
  packetization, crypto primitives).
- **`hjytry/tuya-ble-sdk`** — a mirror of Tuya's device-side C SDK. Its
  `sdk/include/tuya_ble_data_handler.h` is the **authoritative command-code list**, and
  `sdk/src/tuya_ble_data_handler.c` is the authoritative frame handler. (Read 2026-12-05.)

The one previously-missing piece — the Wi-Fi network-config command — is now **confirmed** from the
SDK (see below). What remains is empirical: which of the two session-key regimes this unit demands.

## GATT (FD50) — confirmed on the W1 (Phase 0)
- Service `0000fd50-…`; write char `…0001-…07d0` (write/wwr), notify `…0002-…07d0`, read `…0003`.
- Advertisement: manufacturer id `0x07D0`, service data on FD50 = `43 04 00 10` + 16-char product id.

## Advertisement → device uuid
`uuid = AES-CBC(key=md5(product_id), iv=md5(product_id)).decrypt(manufacturer_payload[off:])`,
`bound = payload[0] & 0x80`, `protocol_major = payload[1]`. Offsets differ by device family
(the lib uses payload[6:] for 22-byte A201 devices); for the W1's 20-byte `00 00 04 21`+16
payload the encrypted uuid is the trailing 16 bytes — to confirm against the cloud uuid.

## Frame + packetization (reusable as-is)
- Frame (plaintext): `>I I H H` = `[seq][reply=0][command][len]` + data + `crc16(2, BE)`, zero-padded to 16.
  `crc16`: poly 0xA001, init 0xFFFF.
- Envelope: `\x00`+raw (security flag 0, plaintext) or `\x04`+iv(16)+`AES-CBC(key,iv).encrypt(raw)`.
- BLE packets (≤20 B): first = `varint(0) + varint(total_len) + 0x30 + chunk`; rest = `varint(n) + chunk`.
- Decode notify: reassemble by the varint packet index + total length, then decrypt/parse the frame.

## Command codes — CONFIRMED from `tuya_ble_data_handler.h`
APP→BLE and BLE→APP reuse the same code (direction by who sends). Request names shown.

| Code | Symbol | Role |
|---|---|---|
| `0x0000` | `FRM_QRY_DEV_INFO_REQ` | device info (protocol ver, srand, bound flag, **security level**) |
| `0x0001` | `PAIR_REQ` | pair: app delivers uuid + key material + device_id; device stores a `login_key` |
| `0x0002` | `FRM_CMD_SEND` | command passthrough |
| `0x0003` | `FRM_STATE_QUERY` | state query |
| `0x0004` | `FRM_LOGIN_KEY_REQ` | login-key exchange |
| `0x0005` | `FRM_UNBONDING_REQ` | unbind |
| `0x0006` | `FRM_DEVICE_RESET` | reset/remove |
| `0x000C–0x0010` | `FRM_OTA_*` | OTA |
| `0x0012` | `FRM_FACTORY_TEST_CMD` | factory test |
| `0x0014` | `FRM_ANOMALY_UNBONDING_REQ` | anomaly unbind |
| **`0x0015–0x0017`** | **`FRM_AUTHENTICATE_PHASE_1/2/3`** | **certificate mutual auth** (new security; see below) |
| **`0x0021`** | **`FRM_NET_CONFIG_INFO_REQ`** | **Wi-Fi network config — SSID + password + token** |
| `0x0022` | `FRM_NET_CONFIG_RESPONSE_REPORT_REQ` | device → app: net-config / activation result |
| `0x0023` | `FRM_DATA_PASSTHROUGH_REQ` | passthrough |
| `0x0027` | `FRM_DP_DATA_WRITE_REQ` | DP write (matches `local-tuya-ble` `DPS_V4`) |
| `0x8001+` | `FRM_*_REPORT` | device → app reports (status, DP, time, weather…) |

**Pre-bond allowlist** (`tuya_ble_data_handler.c:430`): before `BONDING_CONN`, the device only
accepts `QRY_DEV_INFO`, `PAIR`, `LOGIN_KEY`, `FACTORY_TEST`, **`NET_CONFIG_INFO`**,
`ANOMALY_UNBONDING`, and `AUTHENTICATE_1/2/3`. So **net-config is accepted in the unbound,
provisioning state** — exactly what a factory-reset onboard needs.

## The network-config command (`0x0021`) — payload layout (CONFIRMED)
`tuya_ble_handle_net_config_info_req()` (`…_data_handler.c:1575`): after frame parse it reads
`data_len = recv_data[11]<<8 | recv_data[12]` and copies `recv_data[13 : 13+data_len]` straight to
the firmware callback `TUYA_BLE_CB_EVT_NETWORK_INFO` as `network_data.p_data`. The SDK does **not**
interpret the bytes — the firmware does. Per Tuya's app/SDK docs that payload is an **unformatted
JSON string**:

```json
{"wifi_ssid":"<ssid>","password":"<pass>","token":"<region><token><secret>"}
```

where `token` is the cloud **authToken** = `region(2) + token(8) + secret(n)` from
`POST /v1.0/device/paring/token` (BLE token also returns `encrypt_key` + `random`; see
[`phase1-token-audit.md`](phase1-token-audit.md)). Device replies `0x0021` with 1 byte
(`0`=accepted, `1`=fail), then — after it joins Wi-Fi and activates against Tuya cloud — pushes the
result on `0x0022`. We poll `GET /v1.0/device/paring/tokens/{token}` for the cloud side of the bind.

## Two session-key regimes — THE decisive unknown
The `encry_mode` byte in each frame selects how it is keyed. Which regime the device requires is
announced in its `0x0000` DEVICE_INFO response (protocol version + security flag). We have NOT yet
read that from the never-paired unit (needs it in pairing mode) — it is the one empirical fact that
decides whether the cloud-assisted Linux pairer is straightforward or hard.

1. **Legacy / standard security (login-key + srand).** `session_key = MD5(key_material ‖ srand)`,
   `srand` from the DEVICE_INFO response. For bound *control*, `key_material = local_key[:6]`
   (community-confirmed: ShonP40/Tuya-BLE #53, praga/fingerbot-automation). For first-*pairing*, the
   key material is seeded from the cloud token (`secret` / `encrypt_key`+`random`). **Reproducible
   from Linux** with a token we mint ourselves → this is the happy path.

2. **New security — certificate mutual auth (`0x0015–0x0017`).** `…_data_handler.c:636–883`:
   phase-1 exchanges randoms, phase-2 the device returns a **device certificate** and signs the
   server random, phase-3 verifies the **device cert** and a **server-signed** random (64-byte ECC
   signatures, 65-byte responses). This is PKI rooted in a per-device cert + a Tuya server key —
   **not locally reproducible**, and even the cloud-assisted client would need the app's signing path
   / server cooperation. If the W1 mandates this, the cloud-assisted BLE pairer is materially harder
   and Route A (AP/EZ) or a sniffer-corroborated capture becomes more attractive.

## Still to recover / decide (Phase 2 → 3)
- **Run `0x0000` DEVICE_INFO on the never-paired unit** (our `scripts/ble_deviceinfo.py`, plaintext,
  read-only) → read protocol version + security flag → pick the regime above. *Blocks the build.*
- Confirm the exact first-pair key derivation for regime 1 (how `secret`/`encrypt_key`/`random` map
  to the AES key + iv) — from a sniffer capture of our own app-pairing (we own the token, so we can
  decrypt it) or an `jadx` decompile of the Smart Life activator.
- Confirm whether the W1 also honours **AP/EZ Wi-Fi provisioning** (see Route A), which would skip
  the BLE crypto entirely. See [`ble-zero-cloud-path.md`](ble-zero-cloud-path.md) for the no-cloud
  angle on all of the above.
