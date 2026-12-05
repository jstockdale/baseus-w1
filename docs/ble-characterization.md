# Phase 0 — Read-only BLE characterization of the Baseus W1

Date: 2026-12-04. Tool: `scripts/ble_characterize.py` (bleak 3.1.0), tablet hci0.
Both W1 units share product ID `2vbyhnlcfcljbynb` (Tuya category `sp`).

## Advertisement (pairing mode)

Never-paired unit, address `CC:21:9D:72:86:E4`, name `TUYA_`, RSSI -40:

- **Service UUID:** `0000fd50-0000-1000-8000-00805f9b34fb` (Tuya)
- **Service data [FD50]:** `43 04 00 10` + `2vbyhnlcfcljbynb`
  - `43 04 00 10` = header; `00 10` = length 16 of the product-id ASCII that follows.
- **Manufacturer data [0x07D0 = Tuya]:** `00 00 04 21` + 16 bytes
  - new unit:  `e7 e8 da d8 e1 7f 2e 21 85 bf 65 0f 78 19 d5 15`
  - paired unit (`CC:21:9D:72:8A:B6`, from the 2026-12-04 scan): `aa 6c 24 81 ff 1c 33 f7 e8 77 60 e2 8d c6 c6 36`
  - The `00 00 04 21` prefix is shared; the 16-byte tail is **device-unique** — almost
    certainly the device id / address material used by pairing. Decoding it (plain vs.
    obfuscated/encrypted) is a Phase 2 target.

Note: a never-paired W1 only advertises `TUYA_` after SYNC is held (~5 s) to enter pairing
mode; on plain power-up it stays silent (solid blue). A unit removed from the app boots
straight into pairing mode.

## GATT table (service 0xFD50) — the documented Tuya FD50 layout

| Characteristic | Handle | Properties | Role |
|---|---|---|---|
| `00000001-0000-1001-8001-00805f9b07d0` | 2 | write, write-without-response | app → device |
| `00000002-0000-1001-8001-00805f9b07d0` | 4 | notify (CCCD @6) | device → app |
| `00000003-0000-1001-8001-00805f9b07d0` | 7 | read | returned empty |

MTU: negotiated to the 23-byte default (20-byte ATT payloads). The device may accept a
larger single write after an MTU exchange (seen on other FD50 devices); to be tested.

## Gate G0 — status

Met for the GATT/advert surface: we know exactly which characteristics to write/subscribe,
the product id, and the device-unique advert value. **Open:** the protocol version
(v3 vs v4 / old- vs new-security) and the `DEVICE_INFO` contents (srand, device id, flags)
are only obtainable by exchanging a framed `DEVICE_INFO` command — and that first exchange
is keyed from a pairing-phase secret we do not yet have. So DEVICE_INFO decode and the
session-key derivation move to **Phase 1 (token/secret audit)** and **Phase 2 (capture +
app decompile)**. This matches the plan's gating: the crypto is the make-or-break, not the
transport.
