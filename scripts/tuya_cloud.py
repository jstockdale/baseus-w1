#!/usr/bin/env python3
"""Minimal signed Tuya Cloud API client for the baseus-w1 project (Phase 1).

Reads credentials from an env file (default ~/.local/share/baseus-w1/tuya-cloud.env
with TUYA_CLIENT_ID / TUYA_CLIENT_SECRET / TUYA_ENDPOINT). Implements the Tuya
HMAC-SHA256 request signing so we can:

  token                      fetch + print a cloud access token (verifies creds)
  devices                    list devices for all linked app accounts (+ local_key, uuid)
  users                      list the linked app-account users (uid)
  get  <path>                signed GET  of an arbitrary API path
  post <path> '<json>'       signed POST of an arbitrary API path (for the token audit)

Signing: sign = HMAC_SHA256(client_id [+ access_token] + t + nonce + stringToSign).
stringToSign = METHOD "\n" SHA256(body) "\n" (headers) "\n" path.  nonce = "".
"""
import hashlib
import hmac
import json
import os
import sys
import time
import urllib.request

ENV_PATH = os.environ.get(
    "TUYA_CLOUD_ENV", "/home/ubuntu/.local/share/baseus-w1/tuya-cloud.env"
)
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


def load_env(path):
    env = {}
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if line and "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


ENV = load_env(ENV_PATH)
CID = ENV["TUYA_CLIENT_ID"]
SECRET = ENV["TUYA_CLIENT_SECRET"]
ENDPOINT = ENV.get("TUYA_ENDPOINT", "https://openapi.tuyaus.com").rstrip("/")


def _sign(payload: str) -> str:
    return hmac.new(SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest().upper()


def _string_to_sign(method: str, path: str, body: bytes) -> str:
    return f"{method}\n{hashlib.sha256(body).hexdigest()}\n\n{path}"


def _do(method: str, path: str, body: bytes | None, token: str | None):
    t = str(int(time.time() * 1000))
    body = body if body is not None else b""
    sts = _string_to_sign(method, path, body)
    base = CID + (token or "") + t + sts
    headers = {
        "client_id": CID,
        "sign": _sign(base),
        "t": t,
        "sign_method": "HMAC-SHA256",
        "Content-Type": "application/json",
    }
    if token:
        headers["access_token"] = token
    req = urllib.request.Request(
        ENDPOINT + path, data=body if body else None, headers=headers, method=method
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def get_token() -> str:
    resp = _do("GET", "/v1.0/token?grant_type=1", None, None)
    if not resp.get("success"):
        raise SystemExit(f"token request failed: {resp}")
    return resp["result"]["access_token"]


def api(method: str, path: str, body=None):
    token = get_token()
    body_bytes = (
        json.dumps(body, separators=(",", ":")).encode() if body is not None else None
    )
    return _do(method, path, body_bytes, token)


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    cmd = sys.argv[1]
    if cmd == "token":
        print(json.dumps(_do("GET", "/v1.0/token?grant_type=1", None, None), indent=2))
    elif cmd == "devices":
        print(json.dumps(api("GET", "/v1.0/iot-01/associated-users/devices?size=50"), indent=2))
    elif cmd == "users":
        # schema/app users for this project's linked accounts
        print(json.dumps(api("GET", "/v1.0/apps/schema/users?page_no=1&page_size=50"), indent=2))
    elif cmd == "get":
        print(json.dumps(api("GET", sys.argv[2]), indent=2))
    elif cmd == "post":
        body = json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}
        print(json.dumps(api("POST", sys.argv[2], body), indent=2))
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
