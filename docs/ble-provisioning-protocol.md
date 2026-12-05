# Tuya BLE provisioning protocol — what we know (Phase 2, in progress)

Transport, crypto and base command codes below are derived from the MIT-licensed
`Wheemer/local-tuya-ble` (`custom_components/tuya_ble/`), which we can reuse. The one
combo-specific gap — the Wi-Fi network-config command — is still to be recovered.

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

## Crypto
- `login_key = md5(local_key derivation material)`; `session_key = md5(login_key + device_random)`,
  `device_random` from the DEVICE_INFO reply. Security flags: login `0x04/0x05`, session higher
  (one report: `0x0e` login, `0x0f` session). For the cloud-assisted combo case, the session key is
  expected to come from the token's `encrypt_key` + `random` rather than a local_key — TO CONFIRM.

## Command codes (`TuyaBLECode`)
`DEVICE_INFO=0x0000`, `PAIR=0x0001`, `DPS=0x0002`, `DEVICE_STATUS=0x0003`, `UNBIND=0x0005`,
`RESET=0x0006`, OTA `0x000C–0x0010`, `DPS_V4=0x0027`.
**Missing:** the Wi-Fi + Bluetooth combo **network-config** command (carries SSID, password, and the
authToken `region+token+secret`). Not present in the BLE-native command set above.

## Local (no-cloud) pair sequence — for BLE-native devices (reference)
1. `packets(1, DEVICE_INFO)` plaintext.
2. `packets(2, PAIR, uuid(16) + login_key(6) + device_id)` plaintext → device accepts a client key.
3. Reconnect; `packets(1, DEVICE_INFO, key=login_key)` encrypted → reply confirms binding.

## Still to recover (Phase 2)
The combo network-config command id + payload layout, and whether the combo session key is seeded
by the cloud `encrypt_key`/`random`. Routes: decompile the Smart Life app's BLE provisioning module
(jadx), and/or a sniffer capture of a real phone↔camera pairing (corroboration; app-side `encrypt_key`
is unknown to us so a passive capture is partly ciphertext).
