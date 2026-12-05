#!/usr/bin/env python3
"""Read-only BLE characterization of a Tuya device (Baseus W1) — Phase 0.

Two modes, neither of which sends any provisioning command:

  scan [seconds]       List BLE advertisers, flagging Tuya ones (name TUYA_,
                       service 0xFD50, or manufacturer id 0x07D0), and decode
                       the Tuya advertisement payload (service data / mfr data).

  gatt <address>       Connect and enumerate the full GATT table (services,
                       characteristics + properties + descriptors) and the MTU.
                       Read-only: reads readable characteristics, writes nothing.

Usage:
  python ble_characterize.py scan 20
  python ble_characterize.py gatt AA:BB:CC:DD:EE:FF
"""
import asyncio
import sys

from bleak import BleakScanner, BleakClient

TUYA_SVC = "0000fd50-0000-1000-8000-00805f9b34fb"
TUYA_MFR = 0x07D0


def _hex(b: bytes) -> str:
    return b.hex(" ")


def _ascii(b: bytes) -> str:
    return "".join(chr(x) if 32 <= x < 127 else "." for x in b)


def _describe_tuya_adv(adv) -> list[str]:
    """Best-effort decode of the Tuya advertisement (raw + ascii + known bits)."""
    out = []
    for uuid, data in (adv.service_data or {}).items():
        if uuid.lower() == TUYA_SVC:
            out.append(f"  service_data[FD50] = {_hex(data)}   |{_ascii(data)}|")
            # Observed layout: 43 04 00 10 <...product id ascii...>
            if len(data) >= 4:
                out.append(f"    hdr={_hex(data[:4])}  tail_ascii=|{_ascii(data[4:])}|")
    for cid, data in (adv.manufacturer_data or {}).items():
        tag = "  <-- Tuya (0x07D0)" if cid == TUYA_MFR else ""
        out.append(f"  mfr_data[0x{cid:04x}] = {_hex(data)}   |{_ascii(data)}|{tag}")
    return out


def _is_tuya(adv) -> bool:
    name = (adv.local_name or "")
    uuids = [u.lower() for u in (adv.service_uuids or [])]
    return (
        name.upper().startswith("TUYA")
        or TUYA_SVC in uuids
        or TUYA_MFR in (adv.manufacturer_data or {})
    )


async def scan(seconds: float):
    print(f"Scanning {seconds:.0f}s for BLE advertisers (Tuya flagged)...\n")
    found = await BleakScanner.discover(timeout=seconds, return_adv=True)
    tuya = []
    for addr, (dev, adv) in found.items():
        if _is_tuya(adv):
            tuya.append((addr, dev, adv))
    print(f"Heard {len(found)} device(s); {len(tuya)} look like Tuya.\n")
    for addr, dev, adv in sorted(tuya, key=lambda t: -(t[2].rssi or -999)):
        print(f"=== {addr}  name={adv.local_name!r}  rssi={adv.rssi}")
        print(f"    service_uuids={adv.service_uuids}")
        for line in _describe_tuya_adv(adv):
            print(line)
        print()


async def gatt(address: str):
    print(f"Connecting to {address} (read-only GATT enumeration)...\n")
    async with BleakClient(address) as client:
        print(f"Connected. MTU = {client.mtu_size}\n")
        for svc in client.services:
            print(f"[service] {svc.uuid}  ({svc.description})")
            for ch in svc.characteristics:
                props = ",".join(ch.properties)
                print(f"    [char] {ch.uuid}  handle={ch.handle}  props={props}")
                if "read" in ch.properties:
                    try:
                        val = await client.read_gatt_char(ch)
                        print(f"           read = {_hex(val)}   |{_ascii(val)}|")
                    except Exception as e:  # noqa: BLE001
                        print(f"           read failed: {e}")
                for d in ch.descriptors:
                    print(f"        [desc] {d.uuid}  handle={d.handle}")
            print()


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    mode = sys.argv[1]
    if mode == "scan":
        secs = float(sys.argv[2]) if len(sys.argv) > 2 else 20.0
        asyncio.run(scan(secs))
    elif mode == "gatt":
        if len(sys.argv) < 3:
            print("gatt mode needs an address")
            sys.exit(1)
        asyncio.run(gatt(sys.argv[2]))
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
