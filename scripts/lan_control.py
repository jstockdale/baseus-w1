#!/usr/bin/env python3
"""Local (LAN) control of the W1 via tinytuya, using the local_key we pulled
from the cloud in Phase 1. No cloud round-trip — talks to the camera on port 6668.

Reads W1_DEVICE_ID / W1_LOCAL_KEY from ~/.local/share/baseus-w1/tuya-cloud.env.

  status                 auto-detect the protocol version and print the live DPS
  set <dp> <value>       set data-point <dp> to <value> (true/false/int/str), read back

Usage: lan_control.py status [ip]
       lan_control.py set 101 false [ip]
"""
import json
import os
import sys
import time

import tinytuya

ENV = "/home/ubuntu/.local/share/baseus-w1/tuya-cloud.env"
DEFAULT_IP = "192.168.1.91"


def load_env(path):
    env = {}
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if line and "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def connect(ip):
    env = load_env(ENV)
    dev_id, key = env["W1_DEVICE_ID"], env["W1_LOCAL_KEY"]
    for ver in (3.4, 3.3, 3.5, 3.2, 3.1):
        d = tinytuya.Device(dev_id, ip, key)
        d.set_version(ver)
        d.set_socketTimeout(5)
        data = d.status()
        if isinstance(data, dict) and "dps" in data:
            print(f"connected (protocol {ver})")
            return d, data
        err = data.get("Error") if isinstance(data, dict) else data
        print(f"  version {ver}: {err}")
    raise SystemExit("could not read status at any protocol version")


def coerce(v):
    if v.lower() in ("true", "false"):
        return v.lower() == "true"
    try:
        return int(v)
    except ValueError:
        return v


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "status":
        ip = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_IP
        _, data = connect(ip)
        print(json.dumps(data.get("dps", {}), indent=2))
    elif cmd == "set":
        dp, value = sys.argv[2], coerce(sys.argv[3])
        ip = sys.argv[4] if len(sys.argv) > 4 else DEFAULT_IP
        d, before = connect(ip)
        print(f"before dp[{dp}] = {before.get('dps', {}).get(dp)}")
        result = d.set_value(dp, value)
        print(f"set result: {result}")
        after = d.status()
        print(f"after  dp[{dp}] = {after.get('dps', {}).get(dp)}")
    elif cmd == "rtsp":
        # toggle the camera's built-in local RTSP server (DP 250), no cloud
        sub = sys.argv[2] if len(sys.argv) > 2 else "status"
        ip = sys.argv[3] if len(sys.argv) > 3 else DEFAULT_IP
        d, data = connect(ip)
        cur = data.get("dps", {}).get("250")
        if sub == "status":
            print(cur)
        elif sub in ("on", "off"):
            cfg = json.loads(cur) if cur else {"url": "", "auth": {"enabled": False, "username": "", "password": ""}}
            cfg["enabled"] = sub == "on"
            print("set:", d.set_value("250", json.dumps(cfg)))
            time.sleep(5)
            print("now:", d.status().get("dps", {}).get("250"))
        else:
            print("rtsp on|off|status")
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
