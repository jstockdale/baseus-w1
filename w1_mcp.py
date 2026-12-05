#!/usr/bin/env python3
"""MCP server for the Baseus W1 cameras — thin wrapper over w1_core (local, no cloud).

Lets an MCP client (e.g. Claude) see through and operate the camera so we can
co-work on visual tasks. Every tool call is written to the shared audit log.

Tools: list_cameras, camera_snapshot, camera_record, camera_status, camera_set,
camera_rtsp. Config + audit log live under ~/.local/share/baseus-w1/.
"""
import functools

from mcp.server.fastmcp import FastMCP, Image

import w1_core as core

mcp = FastMCP("baseus-w1")


def audited(tool):
    def deco(fn):
        @functools.wraps(fn)
        def wrap(*a, **k):
            args = {**{f"arg{i}": v for i, v in enumerate(a)}, **k}
            try:
                r = fn(*a, **k)
                summary = f"image ({len(r.data)} bytes)" if isinstance(r, Image) else str(r)[:400]
                core.write_audit(tool, args, True, summary, "mcp")
                return r
            except Exception as e:  # noqa: BLE001
                core.write_audit(tool, args, False, f"ERROR: {e}", "mcp")
                raise
        return wrap
    return deco


@mcp.tool()
@audited("list_cameras")
def list_cameras() -> str:
    """List the configured W1 cameras and whether each responds on the LAN."""
    rows = core.list_cameras()
    return "\n".join(
        f"{c['name']}: {c['label']} @ {c['ip']} — {'online' if c['online'] else 'offline'}"
        for c in rows
    ) or "no cameras configured"


@mcp.tool()
@audited("camera_snapshot")
def camera_snapshot(camera: str = "") -> Image:
    """Capture a current still frame from the camera so it can be viewed (enables local RTSP if off)."""
    return Image(data=core.snapshot_bytes(camera), format="jpeg")


@mcp.tool()
@audited("camera_record")
def camera_record(seconds: int = 10, camera: str = "") -> str:
    """Record a short video clip (1–300 s) to a .mkv file. Returns the saved path and size."""
    path, size = core.record_clip(seconds, camera)
    return f"recorded ~{int(seconds)}s -> {path} ({size // 1024} KB)"


@mcp.tool()
@audited("camera_status")
def camera_status(camera: str = "") -> str:
    """Report the camera's current settings (privacy, night vision, recording, etc.)."""
    s = core.status(camera)
    return "\n".join(f"{k}: {v}" for k, v in s.items())


@mcp.tool()
@audited("camera_set")
def camera_set(setting: str, value: str, camera: str = "") -> str:
    """Change a camera setting. value: on/off, a number, or an enum value.

    Toggles: privacy, led, flip, motion, recording, siren, mic, humanoid_filter,
      object_outline, motion_zones, pet_detection, vehicle_detection, osd.
    Levels: volume (1-100), siren_volume (0-100), motion_sensitivity (0|1|2),
      record_mode (1=event|2=continuous), auto_delete_day (-1=off, else days).
    Actions (value ignored): reboot, format_sd (ERASES the SD card).
    nightvision (auto|ir_mode|color_mode) is accepted but ignored by this unit's
    firmware — it stays on auto.
    """
    try:
        v, ok = core.set_setting(setting, value, camera)
    except ValueError as e:
        return str(e)
    return f"set {setting} -> {v} ({'ok' if ok else 'sent'})"


@mcp.tool()
@audited("camera_rtsp")
def camera_rtsp(enable: bool, camera: str = "") -> str:
    """Turn the camera's built-in local RTSP server on or off."""
    on, url = core.set_rtsp(enable, camera)
    return f"rtsp {'on' if on else 'off'}  url={url or '(none)'}"


if __name__ == "__main__":
    mcp.run()
