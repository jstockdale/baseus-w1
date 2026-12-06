# Tuya BLE provisioning on the W1: the working recipe

**Status (2026-12-05): solved and in use.** `scripts/w1pair.py` onboards a factory-reset W1 onto
Wi-Fi from Linux over Bluetooth, with no phone. It has paired the same unit twice, with a BLE
token and then with an EZ token, ~14 s each, and the camera then streamed 4K over the LAN.

Every statement below is marked **proven** (bytes we sent and received, a decryption that passed
its CRC, or code read directly) or **inferred**.

## The recipe (proven)

1. Connect to GATT service `0xFD50`. Subscribe to notify `00000002-0000-1001-8001-00805f9b07d0`,
   write to `00000001-…-07d0`.
2. Send **DEVICE_INFO** (cmd `0x0000`) in **plaintext** with a 2-byte big-endian payload = the app's
   max packet size (MTU - 3). Protocol v4 disconnects on an empty payload. The reply is plaintext
   too (121-byte payload; layout below).
3. Mint an activation token from our own Tuya IoT project:
   `POST /v1.0/device/paring/token` with `paring_type` **`EZ`** (no uuid needed) or `BLE`
   (`extension.uuid` required, but the cloud did **not** check that it matched the device).
4. Send **net-config** (cmd `0x0021`) in **plaintext**. The payload is UTF-8 JSON plus one `0x00`:
   `{"token":"<region(2)+token(8)+secret>","ssid":"<ssid>","pwd":"<password>"}`
5. The camera joins Wi-Fi and activates against Tuya with that token. Poll
   `GET /v1.0/device/paring/tokens/{token}` until `success` lists the new device, then read its
   id and `local_key` from `GET /v1.0/iot-01/associated-users/devices`.

Each pairing creates a **new cloud device id and a new local_key**. Anything that stores them
(`cameras.json`) has to be updated after a re-pair.

The camera answers the plaintext net-config **encrypted** (flags 2, then 5), but acts on it. Treat
those replies as acknowledgements only; the cloud poll is the source of truth for success.

## Transport (proven)

- Per GATT write: `varint(packet#)`; packet 0 also carries `varint(total_len)` and one version byte
  (we send `0x30`; the app sends `0x4N`, protocol 4 plus a message counter; the camera accepts both).
- Reassembled **envelope**: `0x00 ‖ frame` (plaintext), or `flag ‖ IV(16) ‖ AES-128-CBC(key, IV,
  frame)` with NoPadding over a zero-padded frame.
- **Frame**: `>IIHH` = seq, ack_sn, cmd, len; then data; then CRC16 (poly 0xA001 reflected, init
  0xFFFF, appended big-endian); zero-padded to a multiple of 16. On the device side the length sits
  at envelope `[11:13]` and the data at `[13:]` (the envelope includes the flag byte).

## DEVICE_INFO reply (proven for offsets read)

`[0:2]` fw short, `[2:4]` protocol (W1: **4.4**), `[4]` flag byte (W1: `0x05`: no advanced
encryption, no auth-on-connect), `[5]` bound, `[6:12]` **srand** (fresh per connection), `[12:14]`
hw short, `[14:46]` a 32-byte field the app calls `authKey`. That field is constant per device but
is **not** the device's secret key (see KEY_2 below). For protocol ≥ 3.3 the app sets `newAuthKey`.

## Session keys (derivations proven from the Tuya BLE SDK bytecode)

Source: Tuya's public Maven artifact `com.thingclips.smart:thingsmart-bluetooth:5.17.2` (the same
BLE SDK the Smart Life app ships), method `getSecretKey(int)` of the protocol-v4 delegate. The
digest is **MD5** (`MessageDigest.getInstance("MD5")`). `srand` = DEVICE_INFO `[6:12]`.

| Flag | Key | Inputs come from |
|---|---|---|
| 0 | none (plaintext) | |
| 1 | `hex(encryptedAuthKey)` | cloud (mobile API) |
| 2 | `MD5(base ‖ srand)`, `base` = the device's manufacturing auth key | device secret; cloud holds an encrypted copy |
| 4 | `MD5(loginKey)` | `loginKey = local_key[:6]` |
| 5 | `MD5(loginKey ‖ srand)`: SESSION_KEY | **proven by decryption**, see below |
| 11 | `hex(encryptedAuthKey)`; the cloud `random` is sent as the **IV** of the first flag-11 frame | cloud token `encrypt_key` / `random` (inferred same role) |
| 12 | `MD5(key11 ‖ srand)` | as above |
| 14 | `MD5(loginKeyComplete + secretKey)` | cloud activation (mobile API only) |
| 15 | `MD5(loginKeyComplete + secretKey ‖ srand)` | cloud activation (mobile API only) |

**Verification.** After our second plaintext pairing the camera sent one flag-5 frame. With
`KEY_5 = MD5(local_key[:6] ‖ srand)` it decrypts to a CRC-valid frame
`cmd 0x801F: 00000004 {"type":0,"stage":3,"status":9}`, a provisioning-stage report. That
confirms the envelope, frame, CRC, MD5 and `loginKey = local_key[:6]` all at once.

The flag-2 replies did **not** decrypt with anything we hold: the DEVICE_INFO `authKey` field,
the product id, the local key, the device id or the uuid were all tried, across two srands. KEY_2 is
rooted in the device's manufacturing auth key, which is not on the air and not in the open-platform
API.

The legacy native `made_session_key` in `libBleLib.so` is an S-box permutation used only by the v1
protocol delegate. It plays no part on the W1.

## What the phone app does instead (capture of a real app pairing)

The app never sends plaintext. It runs the "new security" flow: DEVICE_INFO under flag 11 (IV =
cloud `random`), certificate mutual auth (`0x0015–0x0017`, the 945-byte camera message is
most likely the device certificate), PAIR (`0x0001`), net-config under flag 12 (≈ 1 KB, likely with
an extra `reg` key from the mobile API `thing.m.device.security.config`), then flag-15 session
traffic. The mapping of capture messages to commands is **inferred**: those frames are encrypted
with that session's keys, which we never held. The W1 does **not** need `reg`, the cert handshake or
PAIR: plaintext `{token, ssid, pwd}` is enough.

The app's net-config JSON may also carry `mac`, `ccode` (country), `staticIp{ip,mask,gw,dns}` and
`reg`. `w1pair.py` can add `mac` and `ccode`; neither was needed.

## Advertisement

Manufacturer id `0x07D0`, data `00 00 04 21` + 16 bytes; service data on FD50 = `43 04 00 10` +
ASCII product id. Bit 7 of the first manufacturer byte is the bound flag. The 16 bytes are a device
constant that the app sends to the cloud (`encryptValue`) to look the device up. The uuid is **not**
recoverable offline from the advert. With an EZ token we don't need it.

## Command codes (from Tuya's device-side BLE SDK, `tuya_ble_data_handler.h`)

| Code | Name | Notes |
|---|---|---|
| `0x0000` | DEVICE_INFO | plaintext accepted while unbound |
| `0x0001` | PAIR | app-only on the W1's path |
| `0x0002` | command passthrough | |
| `0x0015–0x0017` | AUTHENTICATE phase 1–3 | certificate mutual auth (app path) |
| `0x0021` | NET_CONFIG_INFO | Wi-Fi + token; **plaintext accepted while unbound** |
| `0x0022` | NET_CONFIG report | device → app |
| `0x801F` | provisioning stage report | seen decrypted under KEY_5 |

Before bonding, the SDK allowlists DEVICE_INFO, PAIR, LOGIN_KEY, FACTORY_TEST, NET_CONFIG_INFO,
ANOMALY_UNBONDING and AUTHENTICATE 1–3. That allowlist is why a factory-reset unit takes net-config.

## Cloud dependencies (current)

| Step | Needs Tuya cloud? |
|---|---|
| BLE side of pairing | **No** (no keys, no encryption) |
| Activation token | Yes, our own IoT project, any token type |
| Camera activation after it joins Wi-Fi | **Yes**: the camera validates the token with Tuya; this is where its device id and local key come from |
| Reading the new local key | Yes, once per pairing |
| Day-to-day control (LAN 6668) and video (RTSP 8554) | No |

The zero-cloud path and the next experiments are in [`ble-zero-cloud-path.md`](ble-zero-cloud-path.md).

## Using `w1pair.py`

```
w1pair.py pair --ssid <ssid> --password-file <file> [--address AA:BB:..] [--token-type EZ|BLE --uuid U]
w1pair.py pair ... --dry-run     # connect, DEVICE_INFO, mint token, build payload; send nothing
w1pair.py token [--token-type EZ]
w1pair.py --self-test            # offline frame/CRC/payload checks
```

Run it with the project venv (it needs `bleak`). Logs go to `~/.local/share/baseus-w1/pair-logs/`,
with the token, SSID and password masked.

## Sources

- Tuya device-side BLE SDK mirror: `hjytry/tuya-ble-sdk` (`tuya_ble_data_handler.{h,c}`).
- Tuya BLE app SDK: `com.thingclips.smart:thingsmart-bluetooth:5.17.2` from Tuya's public Maven
  (AAR sha256 `b2772a05…f916bf`), decompiled with jadx 1.5.2; `libBleLib.so` disassembled.
- Smart Life `com.tuya.smartlife` 7.13.6 decompile (net-config JSON keys, token composition).
- Our captures and pairing logs (kept outside the repo: they contain tokens and Wi-Fi credentials).
