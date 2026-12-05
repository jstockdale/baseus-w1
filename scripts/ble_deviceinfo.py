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
        pkts = packets(1, 0x0000)
        print(f"sending DEVICE_INFO (cmd 0x0000, plaintext) as {len(pkts)} packet(s):")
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
            else:
                print("   (not plaintext — likely AES-encrypted; needs the session key)")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None))
