#!/usr/bin/env python3
"""w1pair: put a factory-reset Baseus W1 on Wi-Fi from Linux over BLE, no phone.

Cloud-assisted: we mint the activation token from our own Tuya IoT project
(scripts/tuya_cloud.py), hand it to the camera together with the Wi-Fi credentials
over the Tuya FD50 BLE service, then poll the cloud until the camera has activated
and bound to our account.

This first build sends the net-config command (0x0021) in PLAINTEXT (envelope flag 0),
the same way the camera already accepts our plaintext DEVICE_INFO. The phone app
encrypts everything (flags 0x0B/0x0C/0x0F); whether the camera also accepts a plaintext
net-config is exactly what `pair` tests. See docs/ble-provisioning-protocol.md.

  w1pair.py token  [--uuid U]                      mint a BLE pairing token, print it redacted
  w1pair.py pair   --ssid S [--address A] [...]    the real thing (camera must be wiped)
  w1pair.py --self-test                            offline checks of the frame builder

The Wi-Fi password is read from --password-file, or $W1PAIR_WIFI_PASSWORD, or a prompt.
It is never printed or logged. Logs go to ~/.local/share/baseus-w1/pair-logs/ (redacted).
"""
import argparse
import asyncio
import datetime as dt
import getpass
import json
import os
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ble_deviceinfo as bdi  # noqa: E402  (FD50 framing, CRC, reassembly, DEVICE_INFO decode)

CMD_DEVICE_INFO = 0x0000
CMD_NET_CONFIG = 0x0021
CMD_NET_CONFIG_REPORT = 0x0022
LOG_DIR = os.path.expanduser("~/.local/share/baseus-w1/pair-logs")
DEFAULT_TZ = "America/Los_Angeles"


# ---------------------------------------------------------------- pure helpers
def activation_token(region: str, token: str, secret: str) -> str:
    """The string the firmware wants in JSON "token": region(2) + token(8) + secret.

    From the app decompile: ThingSmartNetWork.getRegion() + token + secret, and the
    inverse ActiveTokenBean(s): token = s[2:10], secret = s[10:]."""
    if len(region) != 2 or len(token) != 8 or not secret:
        raise ValueError(f"unexpected token shape: region={len(region)} token={len(token)} "
                         f"secret={len(secret)} chars")
    return region + token + secret


def net_config_payload(token: str, ssid: str, password: str, mac=None, ccode=None) -> bytes:
    """UTF-8 JSON + one 0x00, as the app's sendActivateInfo() builds it.

    Key order follows the app's map (token, mac, ssid, pwd, ccode). The app sends
    pwd "" when ssid is empty; optional keys are left out unless given."""
    m = {"token": token}
    if mac is not None:
        m["mac"] = mac
    m["ssid"] = ssid
    m["pwd"] = password if ssid else ""
    if ccode:
        m["ccode"] = ccode
    return json.dumps(m, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\x00"


def redact_payload(payload: bytes, secrets: list[str]) -> str:
    s = payload.rstrip(b"\x00").decode("utf-8", "replace")
    for sec in secrets:
        if sec:
            s = s.replace(sec, f"<{len(sec)} chars>")
    return s


def frame_unpack(env: bytes):
    """Parse a reassembled plaintext envelope and check its CRC. None if not plaintext."""
    p = bdi.parse_plaintext(env)
    if p is None:
        return None
    raw = env[1:]
    end = 12 + p["len"]
    if len(raw) < end + 2:
        p["crc_ok"] = False
        return p
    (crc,) = struct.unpack(">H", raw[end:end + 2])
    p["crc_ok"] = crc == bdi.crc16(raw[:end])
    return p


def reassemble(pkts: list[bytes]) -> list[bytes]:
    rx = bdi.Receiver()
    for pk in pkts:
        rx.feed(None, bytearray(pk))
    return rx.frames


# ---------------------------------------------------------------- cloud
def cloud():
    import tuya_cloud  # reads ~/.local/share/baseus-w1/tuya-cloud.env at import
    return tuya_cloud


def mint_token(uuid, uid: str, tz: str, kind: str = "BLE") -> dict:
    """Mint a one-shot activation token (300 s). kind "BLE" needs the device uuid in
    extension.uuid and also returns encrypt_key/random (unused by the plaintext path);
    kind "EZ" needs no uuid. Only region+token+secret reach the camera."""
    tc = cloud()
    body = {"uid": uid, "time_zone_id": tz, "paring_type": kind}
    if kind == "BLE":
        if not uuid:
            raise SystemExit("a BLE token needs the device uuid (--uuid)")
        body["extension"] = {"uuid": uuid}
    r = tc.api("POST", "/v1.0/device/paring/token", body)
    if not r.get("success"):
        raise SystemExit(f"token mint failed: code={r.get('code')} msg={r.get('msg')}")
    res = r["result"]
    res["_activation"] = activation_token(res["region"], res["token"], res["secret"])
    res["_minted_at"] = time.time()
    return res


def poll_token(token8: str) -> dict:
    r = cloud().api("GET", f"/v1.0/device/paring/tokens/{token8}")
    return r.get("result") or {"_raw": {k: r.get(k) for k in ("success", "code", "msg")}}


def redact_token(res: dict) -> dict:
    ext = res.get("extension") or {}
    return {
        "region": res.get("region"),
        "token": "<8 chars>" if res.get("token") else None,
        "secret": f"<{len(res.get('secret', ''))} chars>",
        "expire_time": res.get("expire_time"),
        "extension": {k: f"<{len(str(v))} chars>" for k, v in ext.items()},
    }


def cloud_ids(args):
    """The account uid, and the uuid for a BLE token. The uuid is only ever taken from
    --uuid: the env file's W1_UUID belongs to one specific camera, and silently reusing
    it for another unit is wrong even though the cloud accepted it once (2026-12-05)."""
    tc = cloud()
    uid = args.uid or tc.ENV.get("W1_UID_STR") or tc.ENV.get("W1_UID")
    if not uid:
        raise SystemExit("need --uid (or W1_UID_STR in tuya-cloud.env)")
    if args.token_type == "BLE" and not args.uuid:
        raise SystemExit("--token-type BLE needs --uuid <this camera's uuid>; or use --token-type EZ")
    return args.uuid, uid


# ---------------------------------------------------------------- BLE session
class Link:
    def __init__(self, client, log):
        self.c = client
        self.log = log
        self.rx = bdi.Receiver()
        self.seen = 0
        self.frames: list[dict] = []
        self.event = asyncio.Event()

    def on_notify(self, _char, data):
        raw = bytes(data)
        self.log("notify", raw=raw.hex())
        self.rx.feed(_char, bytearray(raw))
        while self.seen < len(self.rx.frames):
            env = self.rx.frames[self.seen]
            self.seen += 1
            p = frame_unpack(env)
            rec = {"flag": env[0], "env_len": len(env)}
            if p is None:
                rec["encrypted"] = True
                rec["env"] = env.hex()
            else:
                rec.update(seq=p["seq"], reply=p["reply"], cmd=p["cmd"], len=p["len"],
                           data=p["data"], crc_ok=p["crc_ok"])
            self.frames.append(rec)
            self.log("frame", **{k: (v.hex() if isinstance(v, bytes) else v) for k, v in rec.items()})
            self.event.set()

    async def send(self, seq: int, cmd: int, data: bytes, response: bool, note: str):
        pkts = bdi.packets(seq, cmd, data)
        self.log("send", seq=seq, cmd=f"{cmd:#06x}", data_len=len(data), packets=len(pkts), note=note)
        for pk in pkts:
            await self.c.write_gatt_char(bdi.WRITE, pk, response=response)
            if not response:
                await asyncio.sleep(0.03)

    async def wait_for(self, pred, timeout: float):
        deadline = time.monotonic() + timeout
        while True:
            for f in self.frames:
                if pred(f):
                    return f
            left = deadline - time.monotonic()
            if left <= 0 or not self.c.is_connected:
                return None
            self.event.clear()
            try:
                await asyncio.wait_for(self.event.wait(), min(left, 0.5))
            except asyncio.TimeoutError:
                pass


async def find_camera(address, timeout=15.0):
    from bleak import BleakScanner
    if address:
        dev = await BleakScanner.find_device_by_address(address, timeout=timeout)
        if dev is None:
            raise SystemExit(f"{address} not seen in {timeout:.0f}s. Is the camera wiped and advertising?")
        return dev
    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    for _a, (d, adv) in found.items():
        uuids = [u.lower() for u in (adv.service_uuids or [])]
        if (adv.local_name or "").upper().startswith("TUYA") or bdi.SVC in uuids:
            return d
    raise SystemExit("no TUYA_ / FD50 device advertising. Is the camera wiped and in pairing mode?")


async def pair(args, password: str):
    from bleak import BleakClient

    os.makedirs(LOG_DIR, mode=0o700, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    log_path = os.path.join(LOG_DIR, f"pair_{stamp}.jsonl")
    logf = open(log_path, "w")
    t0 = time.monotonic()

    def log(event, **kw):
        rec = {"t": round(time.monotonic() - t0, 3), "event": event, **kw}
        logf.write(json.dumps(rec) + "\n")
        logf.flush()
        if event not in ("notify",):
            print(f"[{rec['t']:7.2f}] {event} " + " ".join(f"{k}={v}" for k, v in kw.items()), flush=True)

    uuid, uid = cloud_ids(args)
    dev = await find_camera(args.address)
    log("found", address=dev.address, name=dev.name)

    async with BleakClient(dev, timeout=20) as c:
        try:
            # BlueZ only learns the negotiated MTU on demand; bleak 1.x+ keeps the call
            # on the backend object (it was on BleakClient in older releases).
            backend = getattr(c, "_backend", c)
            await backend._acquire_mtu()
        except Exception as e:  # noqa: BLE001
            log("mtu_acquire_skipped", err=str(e))
        log("connected", mtu=c.mtu_size)
        link = Link(c, log)
        await c.start_notify(bdi.NOTIFY, link.on_notify)

        # 1) DEVICE_INFO, plaintext. v4 needs the 2-byte app MTU payload.
        await link.send(1, CMD_DEVICE_INFO, struct.pack(">H", max(20, (c.mtu_size or 23) - 3)),
                        response=False, note="plaintext")
        info = await link.wait_for(lambda f: f.get("cmd") == CMD_DEVICE_INFO, 6)
        if info is None:
            raise SystemExit(f"no DEVICE_INFO reply (frames={link.frames}). Log: {log_path}")
        d = bdi.decode_devinfo(info["data"])
        fl = d["fields"]
        log("device_info", protocol=fl.get("protocol_version"), flag=f"{fl.get('flag_byte', 0):#04x}",
            bound=fl.get("bound"), regime=d.get("regime"))
        if fl.get("bound"):
            raise SystemExit("camera reports BOUND. Wipe it (remove in app + reset) and retry.")

        # 2) mint the token as late as possible: it is one-shot and lives 300 s
        tok = mint_token(uuid, uid, args.tz, args.token_type)
        log("token_minted", **redact_token(tok))
        mac = None
        if args.mac == "devinfo" and fl.get("mac"):
            mac = fl["mac"].replace(":", "")
        elif args.mac not in (None, "none", "devinfo"):
            mac = args.mac
        payload = net_config_payload(tok["_activation"], args.ssid, password, mac=mac, ccode=args.ccode)
        log("net_config_payload", json=redact_payload(payload, [tok["_activation"], password, args.ssid]),
            bytes=len(payload))
        if args.dry_run:
            log("dry_run_stop", note="token minted (unused, expires), nothing sent")
            return

        # 3) net-config, plaintext
        await link.send(2, CMD_NET_CONFIG, payload, response=args.write_response, note="plaintext")
        ack = await link.wait_for(lambda f: f.get("cmd") == CMD_NET_CONFIG or f.get("encrypted"), 10)
        if ack is None:
            log("net_config_no_reply", connected=c.is_connected)
        elif ack.get("encrypted"):
            # Seen on every successful pairing so far: the camera ACCEPTS our plaintext
            # net-config but answers under its own key (flag 2, later 5). Success is
            # decided by the cloud activation poll below, not by this reply.
            log("net_config_encrypted_reply", flag=ack["flag"],
                note="camera answered encrypted (normal); result comes from the cloud poll")
        else:
            status = ack["data"][0] if ack["data"] else None
            log("net_config_ack", status=status, meaning={0: "accepted", 1: "failed"}.get(status, "?"))

        # 4) the camera's own result report (0x0022) after it tries Wi-Fi + cloud
        rep = await link.wait_for(lambda f: f.get("cmd") == CMD_NET_CONFIG_REPORT, args.report_wait)
        if rep is not None:
            log("net_config_report", data=rep["data"].hex(), ascii=bdi._asc(rep["data"]))
        log("ble_done", connected=c.is_connected, frames=len(link.frames))

    # 5) cloud side: has the camera activated on our token?
    deadline = time.monotonic() + args.cloud_wait
    while time.monotonic() < deadline:
        res = poll_token(tok["token"])
        ok, bad = res.get("success") or [], res.get("failed") or []
        log("cloud_poll", success=len(ok), failed=len(bad))
        if ok or bad:
            for s in ok:
                log("activated", device_id_len=len(s.get("device_id", "")), product_id=s.get("product_id"),
                    name=s.get("name"))
            for f in bad:
                log("activation_failed", code=f.get("code"), msg=f.get("msg"))
            break
        await asyncio.sleep(5)
    else:
        log("cloud_timeout", waited_s=args.cloud_wait)
    print(f"log: {log_path}")


# ---------------------------------------------------------------- self-test
def self_test() -> bool:
    ok = True

    def check(name, cond):
        nonlocal ok
        ok = ok and cond
        print(f"[{'PASS' if cond else 'FAIL'}] {name}")

    t = activation_token("AZ", "abcdefgh", "s3cr")
    check("activation token = region+token+secret", t == "AZabcdefghs3cr")
    try:
        activation_token("AZ", "short", "x")
        check("bad token shape rejected", False)
    except ValueError:
        check("bad token shape rejected", True)

    p = net_config_payload(t, "Home Net", "pässword", mac="a1b2c3d4e5f6", ccode="US")
    check("payload ends in a single 0x00", p.endswith(b"\x00") and not p.endswith(b"\x00\x00"))
    check("payload is app-ordered JSON",
          p[:-1] == '{"token":"AZabcdefghs3cr","mac":"a1b2c3d4e5f6","ssid":"Home Net","pwd":"pässword","ccode":"US"}'.encode())
    check("optional keys omitted by default",
          json.loads(net_config_payload(t, "x", "y")[:-1]) == {"token": t, "ssid": "x", "pwd": "y"})
    red = redact_payload(p, [t, "pässword", "Home Net"])
    check("redaction hides token, ssid, password",
          "s3cr" not in red and "pässword" not in red and "Home Net" not in red)

    # round-trip: build the 0x0021 frame exactly as sent, reassemble, check CRC + payload
    pkts = bdi.packets(2, CMD_NET_CONFIG, p)
    check("every BLE packet fits 20 bytes", all(len(x) <= 20 for x in pkts))
    frames = reassemble(pkts)
    check("reassembles to one envelope", len(frames) == 1)
    f = frame_unpack(frames[0])
    check("plaintext flag 0, cmd 0x0021, seq 2", f is not None and frames[0][0] == 0
          and f["cmd"] == CMD_NET_CONFIG and f["seq"] == 2)
    check("CRC16 verifies", f["crc_ok"])
    check("payload survives the round trip", f["data"] == p)
    check("envelope padded to 16", (len(frames[0]) - 1) % 16 == 0)
    # device side reads len at recv_data[11:13] and data at [13:] (recv_data includes the flag byte)
    env = frames[0]
    check("device-side offsets: len at [11:13], data at [13:]",
          struct.unpack(">H", env[11:13])[0] == len(p) and env[13:13 + len(p)] == p)
    print("\nself-test:", "ALL PASS" if ok else "FAILURES ABOVE")
    return ok


# ---------------------------------------------------------------- CLI
def read_password(args) -> str:
    if args.password_file:
        with open(args.password_file) as fh:
            return fh.read().rstrip("\r\n")
    if os.environ.get("W1PAIR_WIFI_PASSWORD"):
        return os.environ["W1PAIR_WIFI_PASSWORD"]
    return getpass.getpass(f"Wi-Fi password for {args.ssid!r}: ")


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ("--self-test", "-t"):
        sys.exit(0 if self_test() else 1)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("token", "pair"):
        s = sub.add_parser(name)
        s.add_argument("--uuid", help="this camera's uuid (needed for --token-type BLE only)")
        s.add_argument("--token-type", choices=("EZ", "BLE"), default="EZ",
                       help="cloud token kind: EZ needs no uuid (default); BLE needs --uuid")
        s.add_argument("--uid", help="account uid (default W1_UID_STR from tuya-cloud.env)")
        s.add_argument("--tz", default=DEFAULT_TZ, help=f"time_zone_id (default {DEFAULT_TZ})")
    s = sub.choices["pair"]
    s.add_argument("--ssid", required=True)
    s.add_argument("--address", help="camera BLE address (default: first TUYA_/FD50 advertiser)")
    s.add_argument("--password-file", help="file holding only the Wi-Fi password")
    s.add_argument("--mac", default=None,
                   help='JSON "mac": omit (default), "devinfo" (from DEVICE_INFO, hex no colons) or a literal')
    s.add_argument("--ccode", default=None, help='JSON "ccode" country code, e.g. US (default: omitted)')
    s.add_argument("--write-response", action=argparse.BooleanOptionalAction, default=True,
                   help="GATT write-with-response for net-config packets (default on)")
    s.add_argument("--report-wait", type=float, default=60, help="seconds to wait for 0x0022 over BLE")
    s.add_argument("--cloud-wait", type=float, default=180, help="seconds to poll the cloud for activation")
    s.add_argument("--dry-run", action="store_true",
                   help="connect, DEVICE_INFO, mint token, build payload; send nothing")
    args = ap.parse_args()

    if args.cmd == "token":
        uuid, uid = cloud_ids(args)
        print(json.dumps(redact_token(mint_token(uuid, uid, args.tz, args.token_type)), indent=2))
    elif args.cmd == "pair":
        password = "" if args.dry_run and not args.password_file else read_password(args)
        asyncio.run(pair(args, password))


if __name__ == "__main__":
    main()
