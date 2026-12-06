#!/usr/bin/env python3
"""Phase 2: probe the W1's Tuya BLE DEVICE_INFO handshake (READ-ONLY).

Connects to the camera's FD50 service, subscribes to the notify characteristic,
sends a DEVICE_INFO (0x0000) command in PLAINTEXT, and dumps the reassembled
notify response for analysis (protocol version, device random/srand, bound flag,
security scheme). It sends NO PAIR and NO network-config command, so it does not
bind or modify the device.

Framing / CRC adapted from the MIT-licensed Wheemer/local-tuya-ble.

Usage: ble_deviceinfo.py [address]   (scans for TUYA_ if no address given)
"""
import asyncio
import struct
import sys

from bleak import BleakScanner, BleakClient

SVC = "0000fd50-0000-1000-8000-00805f9b34fb"
WRITE = "00000001-0000-1001-8001-00805f9b07d0"
NOTIFY = "00000002-0000-1001-8001-00805f9b07d0"


def crc16(raw: bytes) -> int:
    crc = 0xFFFF
    for b in raw:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
    return crc


def variable(value: int) -> bytes:
    out = bytearray()
    while value >= 128:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def packets(sequence: int, command: int, data: bytes = b"") -> list[bytes]:
    raw = struct.pack(">IIHH", sequence, 0, command, len(data)) + data
    raw += struct.pack(">H", crc16(raw))
    raw += b"\0" * ((-len(raw)) % 16)
    envelope = b"\0" + raw  # security flag 0 = plaintext
    out: list[bytes] = []
    pos = 0
    while pos < len(envelope):
        header = variable(len(out))
        if not out:
            header += variable(len(envelope)) + b"\x30"
        chunk = envelope[pos : pos + 20 - len(header)]
        out.append(header + chunk)
        pos += len(chunk)
    return out


class Receiver:
    def __init__(self):
        self.buffer = bytearray()
        self.length = 0
        self.expected = 0
        self.frames: list[bytes] = []

    def feed(self, _char, packet: bytearray):
        if not packet:
            return

        def integer(p):
            v = 0
            for shift in range(0, 28, 7):
                b = packet[p]
                p += 1
                v |= (b & 127) << shift
                if b < 128:
                    return v, p
            raise ValueError

        pos = 0
        try:
            number, pos = integer(0)
            if number == 0:
                self.length, pos = integer(pos)
                pos += 1  # skip the 0x30 marker
                self.buffer.clear()
                self.expected = 0
        except (ValueError, IndexError):
            self.length = 0
            return
        if number != self.expected or not 1 <= self.length <= 4096:
            return
        self.expected += 1
        self.buffer.extend(packet[pos:])
        if len(self.buffer) > self.length:
            self.buffer.clear()
            self.length = 0
            return
        if len(self.buffer) == self.length:
            self.frames.append(bytes(self.buffer))
            self.length = 0


def parse_plaintext(env: bytes):
    if not env or env[0] != 0:
        return None
    raw = env[1:]
    if len(raw) < 12:
        return None
    seq, reply, cmd, length = struct.unpack(">IIHH", raw[:12])
    return {"seq": seq, "reply": reply, "cmd": cmd, "len": length, "data": raw[12 : 12 + length]}


def _asc(b: bytes) -> str:
    return "".join(chr(x) if 32 <= x < 127 else "." for x in b)


# --- DEVICE_INFO (0x0000) response decoder -------------------------------
# Field layout is identical for offsets 0..83 across protocol v3.2 and v4
# (tuya_ble_handle_dev_info_req, hjytry/tuya-ble-sdk, read 2026-12-05); v4
# appends MAC + app-firmware-key at 84+. The decisive field is the flag
# byte at offset 4, whose bits select the security regime.
FLAG_ADV_ENCRYPTION = 0x02   # TUYA_BLE_SECURE_CONNECTION_WITH_AUTH_KEY_ADVANCED_ENCRYPTION compiled in
FLAG_AUTH_ON_CONNECT = 0x08  # certificate mutual auth (0x0015-0x0017) forced on connect
FLAG_BEACON_KEY = 0x10       # beacon key enabled
# bits 0x01|0x04 (=0x05) form the base when the device does NOT register from BLE;
# base is 0x00 when TUYA_BLE_DEVICE_REGISTER_FROM_BLE is set.


def decode_devinfo(data: bytes) -> dict:
    """Decode a plaintext FRM_QRY_DEV_INFO_RESP payload into named fields + a regime verdict."""
    d = {"payload_len": len(data), "fields": {}, "warnings": []}
    f = d["fields"]
    if len(data) < 14:
        d["warnings"].append(f"payload is {len(data)}B — too short for a DEVICE_INFO response (need >=14)")
        return d
    flag = data[4]
    f["fw_version_short"] = f"{data[0]}.{data[1]}"
    f["protocol_version"] = f"{data[2]}.{data[3]}"
    f["flag_byte"] = flag
    f["register_from_ble"] = (flag & 0x05) == 0x00
    f["advanced_encryption"] = bool(flag & FLAG_ADV_ENCRYPTION)
    f["auth_on_connect"] = bool(flag & FLAG_AUTH_ON_CONNECT)
    f["beacon_key"] = bool(flag & FLAG_BEACON_KEY)
    f["bound"] = bool(data[5])
    f["srand"] = data[6:12].hex()
    f["hw_version_short"] = f"{data[12]}.{data[13]}"
    if len(data) >= 46:
        f["register_key"] = data[14:46].hex()  # 32B session register-key material (per-connect, ephemeral)
    if len(data) >= 54:
        f["fw_version"] = f"{data[46]}.{data[47]}.{data[48]}"
        f["hw_version"] = f"{data[49]}.{data[50]}.{data[51]}"
        f["comm_ability"] = (data[52] << 8) | data[53]
    if len(data) >= 77:
        vid = data[55:77]
        f["device_virtual_id"] = vid.decode("ascii") if all(32 <= b < 127 for b in vid) else vid.hex()
    if len(data) >= 84:
        f["wifi_register_mode"] = data[83]
    if len(data) >= 95:  # v4 MAC + app firmware key
        f["mac_addr_type"] = data[88]
        f["mac"] = ":".join(f"{b:02x}" for b in data[89:95])
        klen = data[95]
        if klen in (8, 16) and len(data) >= 96 + klen:
            f["app_firmware_key"] = data[96 : 96 + klen].decode("ascii", "replace")

    if flag & FLAG_AUTH_ON_CONNECT:
        d["regime"] = "CERT-AUTH (hard)"
        d["regime_detail"] = (
            "Device forces certificate mutual auth (0x0015-0x0017) on connect. Session keys are "
            "PKI-rooted (device cert + Tuya server-signed randoms) and are NOT locally reproducible. "
            "Cloud-assisted protocol-replay pairing will not work; a no-cloud onboard then needs the "
            "firmware route (ble-zero-cloud-path.md Route C / OpenIPC)."
        )
    elif flag & FLAG_ADV_ENCRYPTION:
        d["regime"] = "ADVANCED-ENCRYPTION (medium)"
        d["regime_detail"] = (
            "auth_key advanced-encryption is compiled in but not forced on connect. The first-pair "
            "session is likely still derivable from the cloud token's key material (secret / "
            "encrypt_key+random) — cloud-assisted Linux pairing is plausible. Corroborate against a "
            "token capture before building the session code."
        )
    else:
        d["regime"] = "LEGACY login-key + srand (happy path)"
        d["regime_detail"] = (
            "session_key = MD5(key_material || srand), key_material seeded from the cloud pairing "
            "token. Fully reproducible from Linux with a token we mint ourselves -> the cloud-assisted, "
            "phone-free pairer is the straightforward build."
        )
    return d


# fields that identify the physical unit — fine to read on your own device, keep out of public repos
_IDENTITY_FIELDS = {"device_virtual_id", "mac", "mac_addr_type", "app_firmware_key"}


def print_devinfo(data: bytes):
    d = decode_devinfo(data)
    print("   -- DEVICE_INFO decode --------------------------------------")
    for w in d["warnings"]:
        print(f"   ! {w}")
    f = d["fields"]
    if not f:
        return
    print(f"   protocol version : {f['protocol_version']}      flag byte: {f['flag_byte']:#04x}")
    print(f"   bound            : {f['bound']}   ({'already paired' if f['bound'] else 'FACTORY-RESET / unbound'})")
    print(f"   srand (6B)       : {f['srand']}")
    print(
        "   security flags   : "
        + f"advanced_encryption={f['advanced_encryption']} "
        + f"auth_on_connect={f['auth_on_connect']} beacon_key={f['beacon_key']} "
        + f"register_from_ble={f['register_from_ble']}"
    )
    extra = {
        k: v
        for k, v in f.items()
        if k not in _IDENTITY_FIELDS
        and k
        not in {
            "protocol_version", "flag_byte", "bound", "srand",
            "advanced_encryption", "auth_on_connect", "beacon_key", "register_from_ble",
        }
    }
    for k, v in extra.items():
        print(f"   {k:16} : {v}")
    ident = {k: f[k] for k in _IDENTITY_FIELDS if k in f}
    if ident:
        print("   device identity (keep OUT of public repos):")
        for k, v in ident.items():
            print(f"     {k:14} : {v}")
    print(f"\n   >>> REGIME: {d['regime']}")
    print(f"       {d['regime_detail']}")
    print("   ------------------------------------------------------------")


def _self_test():
    """Decode synthetic payloads offline (no device) to verify the field map and verdicts."""

    def sample(flag, bound, proto=(3, 3), v4=False):
        n = 104 if v4 else 84
        b = bytearray(n)
        b[0], b[1] = 1, 10
        b[2], b[3] = proto
        b[4] = flag
        b[5] = bound
        b[6:12] = bytes(range(1, 7))
        b[12], b[13] = 1, 0
        b[14:46] = bytes([0xAB]) * 32
        b[46:49] = bytes([1, 2, 3])
        b[49:52] = bytes([4, 5, 6])
        b[52], b[53] = 0, 1
        b[55:77] = b"vdevid0123456789ABCDEF"
        b[83] = 2
        if v4:
            b[88] = 0
            b[89:95] = bytes([0xAA, 0xBB, 0xCC, 0x11, 0x22, 0x33])
            b[95] = 8
            b[96:104] = b"appfwkey"
        return bytes(b)

    cases = [
        ("legacy, unbound, v3.3", sample(0x05, 0, (3, 3)), "LEGACY", False),
        ("advanced-encryption, unbound, v3.3", sample(0x05 | 0x02, 0, (3, 3)), "ADVANCED", False),
        ("cert-auth on connect, unbound, v4.4", sample(0x02 | 0x08, 0, (4, 4), v4=True), "CERT", False),
        ("legacy, already bound, v4.4", sample(0x05, 1, (4, 4), v4=True), "LEGACY", True),
    ]
    ok = True
    for name, payload, want_regime, want_bound in cases:
        d = decode_devinfo(payload)
        bound = d["fields"]["bound"]
        passed = d["regime"].upper().startswith(want_regime) and bound == want_bound
        ok = ok and passed
        print(f"[{'PASS' if passed else 'FAIL'}] {name}")
        print(f"       -> regime={d['regime']!r} bound={bound} proto={d['fields']['protocol_version']}")
        if not passed:
            print(f"       expected regime starting {want_regime!r}, bound={want_bound}")
    print("\nself-test:", "ALL PASS" if ok else "FAILURES ABOVE")
    return ok


async def main(address):
    if not address:
        print("scanning 12s for a TUYA_ device ...")
        found = await BleakScanner.discover(timeout=12, return_adv=True)
        for a, (d, adv) in found.items():
            uuids = [u.lower() for u in (adv.service_uuids or [])]
            if (adv.local_name or "").upper().startswith("TUYA") or SVC in uuids:
                address = a
                print(f"found {a}  name={adv.local_name!r}  rssi={adv.rssi}")
                break
    if not address:
        print("no TUYA_ device found — is the unit in pairing mode?")
        return
    async with BleakClient(address, timeout=20) as c:
        print(f"connected to {address}, mtu={c.mtu_size}")
        try:
            await c._acquire_mtu()  # BlueZ: trigger real MTU
            print(f"mtu after acquire={c.mtu_size}")
        except Exception as e:  # noqa: BLE001
            print(f"(mtu acquire skipped: {e})")
        rx = Receiver()

        def cb(char, data):
            print(f"  NOTIFY raw: {bytes(data).hex(' ')}")
            rx.feed(char, data)

        await c.start_notify(NOTIFY, cb)
        # Protocol v4 REQUIRES a 2-byte DEVICE_INFO payload = the app's max packet
        # data length (read at recv_data[13..14]); an empty payload makes a v4 device
        # log an error and disconnect. v3/v2 ignore the payload, so sending it is safe
        # for every version. Use MTU-3 (ATT header), clamped to a sane floor.
        mtu_payload = max(20, (c.mtu_size or 23) - 3)
        pkts = packets(1, 0x0000, struct.pack(">H", mtu_payload))
        print(f"sending DEVICE_INFO (cmd 0x0000, plaintext, mtu_payload={mtu_payload}) as {len(pkts)} packet(s):")
        for pkt in pkts:
            print(f"  WRITE: {pkt.hex(' ')}")
            await c.write_gatt_char(WRITE, pkt, response=False)
            await asyncio.sleep(0.05)
        await asyncio.sleep(3)
        if not rx.frames:
            print("no reply; resending DEVICE_INFO with write-WITH-response...")
            for pkt in pkts:
                try:
                    await c.write_gatt_char(WRITE, pkt, response=True)
                except Exception as e:  # noqa: BLE001
                    print(f"  write(response=True) failed: {e}")
                await asyncio.sleep(0.05)
            await asyncio.sleep(4)
        print(f"\n{len(rx.frames)} notify frame(s) received\n")
        for i, env in enumerate(rx.frames):
            print(f"-- frame {i}: security_flag={env[0]:#04x} env_len={len(env)}")
            print(f"   raw: {env.hex(' ')}")
            p = parse_plaintext(env)
            if p:
                print(
                    f"   plaintext cmd={p['cmd']:#06x} reply={p['reply']} len={p['len']}"
                    f"  data={p['data'].hex(' ')}  |{_asc(p['data'])}|"
                )
                if p["cmd"] == 0x0000 and p["len"] >= 14:
                    print_devinfo(p["data"])
            else:
                print("   (not plaintext — likely AES-encrypted; needs the session key)")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] in ("--self-test", "-t"):
        sys.exit(0 if _self_test() else 1)
    asyncio.run(main(args[0] if args else None))
