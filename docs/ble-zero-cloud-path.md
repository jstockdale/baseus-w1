# Zero-cloud pairing — research & staged path

**Goal (stretch).** Onboard a factory-reset W1 onto Wi-Fi and control it **with no Tuya cloud at
all** — not even our own IoT project. This doc tracks the research so we're set up to pursue it
later; the thing we are *building now* is the cloud-assisted, phone-free pairer (see
[`ble-provisioning-protocol.md`](ble-provisioning-protocol.md) and
[`phase1-token-audit.md`](phase1-token-audit.md)).

Everything here assumes a unit **you own**. This is interop/repair on your own hardware.

## Separate the two "no-cloud" goals — they are not equally hard

1. **No-cloud *control* of an already-bound unit.** ✅ **Already achieved.** With the device
   `local_key` (read once from a Tuya IoT project) we drive datapoints over the LAN on port 6668
   (tinytuya) and pull the built-in RTSP stream — no cloud at runtime. Nothing further needed.

2. **No-cloud *first pairing* (onboarding a factory-reset unit).** ❌ **The hard one, and the
   subject of this doc.** A factory-reset unit has *no* `local_key` yet (it is minted by Tuya at
   bind time and regenerated on every re-pair), so the control path above cannot bootstrap it. The
   first secure session is rooted in a per-device manufacturing secret Tuya holds — the cloud token
   is Tuya doing that math for us server-side. Removing the cloud means reproducing that secret
   ourselves.

## The obstacle, precisely

To establish the provisioning session a client must satisfy one of the W1's two security regimes
(which one is announced in the `0x0000` DEVICE_INFO response — **we have not read it yet**):

- **Legacy (login-key + srand).** Session key `= MD5(key_material ‖ srand)`. For first-pair the
  `key_material` comes from the cloud token's `secret`/`encrypt_key`+`random`, which Tuya derives
  from the device's manufacturing **`auth_key`**. *No-cloud here needs the `auth_key` itself* so we
  can derive the same key offline.
- **New security (certificate mutual auth, `0x0015–0x0017`).** ECC device **certificate** +
  **server-signed** randoms. No-cloud here needs the device's private cert **and** Tuya's server
  signing key — the latter is unobtainable. This regime effectively rules out protocol-replay
  no-cloud onboarding; only a firmware route remains.

So: **determining the regime is gate zero.** If it's cert-auth, skip straight to the firmware route.

## Where the secret lives — and why our device is different from most Tuya no-cloud tooling

Most Tuya "local key / cloudcutter" tooling targets **Beken BK7231 Wi-Fi MCUs**, where UUID +
AuthKey sit in a reserved ~16 KB flash KV region that `tyutool` / `bk7231tools` can dump and
decrypt, and `tuya-cloudcutter` exploits to redirect activation. **The W1 is none of that.** It is
an **Axera AX620Q** camera SoC running **Linux** (eMMC / SPI-NAND, secure boot w/ HW crypto). The
Tuya stack here is the **IPC/Linux SDK** (the same stack `tuya-ipc-terminal` talks to), and the
license (uuid / authkey, and any device cert) is a **file or NV partition in the rootfs**, read by a
userspace daemon — not an MCU flash blob. So the extraction path is a Linux-board path, not a
cloudcutter path.

## Extraction routes for the W1 (Axera AX620Q) — in order of appeal

**A. UART console → shell → read the license file (most promising).**
A Brown Fine Security teardown of a different AX620Q camera (Uniview) found a UART header and reached
an **unauthenticated U-Boot console** by pressing `Ctrl+B` to abort autoboot. From U-Boot you can
usually `boot` into a shell (or edit `bootargs` to `init=/bin/sh`), then locate the Tuya license.
Secure boot with HW encryption protects the *boot chain* (signed U-Boot/kernel) but typically does
**not** encrypt the rootfs contents at rest once you have a shell. Target files: the Tuya IPC
SDK license (look for `*.json` / `tuya_*` under `/etc`, `/mnt`, `/data`, or a dedicated NV/`misc`
partition; grep the rootfs for the known `uuid` string). *Needs: USB-TTL adapter, opening the case.*

**B. NAND dump (if the console is locked).** Desolder / clip the SPI-NAND and dump it (CH341A or a
Pi), then `binwalk`/`ubireader` the image to mount the rootfs and extract the license. More invasive;
fallback if A is blocked. Secure boot may sign but not encrypt the rootfs; verify per-partition.

**C. Custom firmware (the fully-sovereign end state).** OpenIPC has active **Axera AX620** U-Boot/
kernel ports (vendor kernel 4.19, media modules loading, RTSP). Replacing the Tuya stack with
OpenIPC removes Tuya entirely — but it's a large effort, risks bricking, and loses the Baseus app
features. This is the "custom firmware" escape named in the original plan, now with a concrete base.

## Staged plan with gates (ZC-n)

- **ZC-0 — regime check.** Run `scripts/ble_deviceinfo.py` on the never-paired unit; record protocol
  version + security flag. *If cert-auth → protocol-replay no-cloud is out; only Route C remains.*
  (This is the same DEVICE_INFO step that gates the cloud-assisted build, so it costs nothing extra.)
- **ZC-1 — get a shell on a unit you own** (Route A; B as fallback). Document the board: UART pinout,
  SoC/NAND marking, whether `Ctrl+B` drops to U-Boot, autoboot env.
- **ZC-2 — locate & extract the license.** Find uuid / authkey / device cert in the rootfs; document
  the path and format (do **not** commit the values — they are per-device secrets, like the
  `local_key`; keep them in `~/.local/share/baseus-w1/` only).
- **ZC-3 — reproduce onboarding offline.** With the authkey (legacy regime), derive the session key
  and drive `0x0000 → PAIR → 0x0021` locally, pointing the device's "cloud" at a local activation
  shim (local MQTT + a minimal `/v1.0/.../active` responder) so it binds without the real cloud. If
  cert-auth or the activation shim proves infeasible, fall back to Route C (OpenIPC).

## Network behaviour & TLS posture (measured 2026-12-05, `netlab` hotspot)

We joined a factory-reset W1 to a tablet hotspot (`netlab/netlab.sh`, SSID W1LAB, our DNS + NAT) and
captured the full onboarding + steady state. Findings:

- **Endpoints**: HTTPS to `a6.tuyaus.com` and `h6-az.iot-dns.com` (activation/config), **MQTT over
  TLS to `m6.tuyaus.com:8886`** (the persistent cloud link), `ty-us-storage30…s3…amazonaws.com`
  (HTTPS), NTP to `ntp.aliyun.com` / `cn.pool.ntp.org`. The region (`a6`/`m6`/`h6-az`) follows the
  `AZ` region code in the activation token we send.
- **All TLS 1.2**, cipher `0xc02b` (ECDHE-ECDSA-AES128-GCM-SHA256). The camera offers only
  ECDHE-ECDSA/RSA GCM suites. **No client certificate** is ever sent — there is no mutual TLS at the
  transport layer (device identity is at the app/BLE layer, not the socket).
- **The camera validates the server certificate chain.** A transparent intercept (`netlab/mitmlab.sh`,
  mitmproxy with its own CA, redirecting the camera's 443+8886) was **rejected**: the camera sent
  `tlsv1 alert unknown ca` and went into connect-retry (the Baseus app shows "failed to connect to
  server"). Evidence: `netlab/captures/mitm_*/VERDICT.txt`. Whether this is full pinning or standard
  trust-store validation we can't distinguish without a publicly-trusted cert for a `*.tuyaus.com`
  name (unobtainable), and it doesn't matter operationally: **any certificate we can mint is
  rejected.**

**Consequence for a local cloud / MQTT redirect.** We *can* steer the camera anywhere at the DNS/IP
layer (we own the hotspot's dnsmasq + NAT). What blocks a local Tuya-compatible server (e.g. an MQTT
broker of our own) is the **server-cert trust check**. To run one, the camera must trust our CA, which
means getting our CA (or a replacement Tuya CA) **into the rootfs trust store** — i.e. the same
UART/flash access as the `auth_key` extraction below. So the UART route now unlocks *both* the offline
session crypto *and* a local cloud. LAN control (6668) and RTSP (8554) are unaffected by any of this.

## Honest verdict (current evidence, revisit as we learn)

- No-cloud **control**: done.
- No-cloud **onboarding**: **plausible but unproven**, and its difficulty hinges on ZC-0. In the
  legacy regime it reduces to a one-time hardware step (UART dump of the authkey on a unit you own)
  plus a local activation shim — genuinely achievable. In the cert-auth regime it collapses to the
  firmware route (OpenIPC), which is sovereign but heavy. Either way it is a hardware-in-the-loop
  effort, not a pure-software one.

## Set-up-for-success checklist (capture opportunistically while building the cloud pairer)

- [x] ZC-0 security flag from DEVICE_INFO: flag `0x05`, LEGACY regime (no cert-auth forced).
- [x] Network/TLS posture mapped; server-cert validation confirmed (needs CA in rootfs for a local cloud).
- [ ] Full advert decode of the never-paired unit (uuid material, protocol major, bound bit).
- [x] The legacy session-key derivation: proven. `KEY_5 = MD5(local_key[:6] ‖ srand)` decrypts a
      real camera frame (see ble-provisioning-protocol.md). The first-pair KEY_2/11 base is the
      device's manufacturing auth_key (not on the air, not in our cloud) → UART route.
- [ ] If/when a unit is ever opened: photos of the board, UART pinout, a NAND dump, and the license
      file path/format (values kept off-repo).
- [ ] Keep a running evidence log; treat every verdict as provisional.

## Sources
- Tuya BLE SDK command/handler source: `hjytry/tuya-ble-sdk` (`sdk/…/tuya_ble_data_handler.{h,c}`).
- AX620Q boot/UART/secure-boot: Axera AX620Q brief; OpenIPC `linux`/`u-boot`/`qemu-bench` Axera PRs;
  Brown Fine Security "Bypassing Restricted Shell on Uniview" (AX620Q UART + U-Boot `Ctrl+B`).
- Tuya credential storage & no-cloud tooling (BK-class, for contrast): `tuya-cloudcutter`,
  `bk7231tools`, `ltchiptool` #23, TuyaOpen license/authorization docs, privacysmarthome local-key
  guide.
