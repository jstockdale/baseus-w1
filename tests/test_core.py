"""Unit tests for w1_core — all offline: no camera, no network, no ffmpeg.

Camera/ffmpeg interactions are faked, so the LAN-control, audit, recordings and
MJPEG-framing logic is exercised deterministically on any machine (and in CI)."""
import json
import os

import pytest

import w1_core as core


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Redirect the module's config/audit/recordings paths into a temp dir."""
    cfg = tmp_path / "cameras.json"
    cfg.write_text(json.dumps({"cameras": [{
        "name": "w1", "label": "W1 Window Camera", "ip": "192.168.1.91",
        "device_id": "dev", "local_key": "key", "version": 3.5,
        "rtsp_port": 8554, "rtsp_path": "axstream0",
    }]}))
    rec = tmp_path / "recordings"
    rec.mkdir()
    monkeypatch.setattr(core, "CONFIG", str(cfg))
    monkeypatch.setattr(core, "AUDIT", str(tmp_path / "audit.log"))
    monkeypatch.setattr(core, "RECDIR", str(rec))
    return tmp_path


class FakeDev:
    def __init__(self):
        self.sets = []

    def set_value(self, dp, v):
        self.sets.append((dp, v))
        return {"dps": {dp: v}}

    def status(self):
        return {"dps": {}}


def test_load_cameras(home):
    cams = core.load_cameras()
    assert "w1" in cams
    assert cams["w1"]["ip"] == "192.168.1.91"


def test_pick_default_and_named(home):
    assert core.pick() == "w1"
    assert core.pick("w1") == "w1"


def test_rtsp_url(home):
    c = core.load_cameras()["w1"]
    assert core.rtsp_url(c) == "rtsp://192.168.1.91:8554/axstream0"


def test_audit_roundtrip_newest_first(home):
    core.write_audit("camera_set", {"setting": "led", "value": "on"}, True, "set led -> True", "web")
    core.write_audit("camera_snapshot", {}, True, "image (1 bytes)", "mcp")
    rows = core.read_audit(10)
    assert len(rows) == 2
    assert rows[0]["tool"] == "camera_snapshot"   # newest first
    assert rows[0]["source"] == "mcp"
    assert rows[1]["args"] == {"setting": "led", "value": "on"}


def test_read_audit_empty(home):
    assert core.read_audit() == []


def test_recordings_lists_files_and_skips_cache_dir(home):
    rec = core.RECDIR
    with open(os.path.join(rec, "w1-a.mkv"), "wb") as fh:
        fh.write(b"x" * 10)
    os.makedirs(os.path.join(rec, "_play"), exist_ok=True)  # must be ignored
    out = core.recordings()
    names = [r["name"] for r in out]
    assert "w1-a.mkv" in names
    assert "_play" not in names
    assert out[0]["size"] == 10
    assert "mtime" in out[0]


def test_set_setting_unknown_raises(home):
    with pytest.raises(ValueError):
        core.set_setting("bogus", "x")


def test_set_setting_coercion(home, monkeypatch):
    dev = FakeDev()
    monkeypatch.setattr(core, "_dev", lambda camera="": (dev, core.load_cameras()["w1"]))
    v, ok = core.set_setting("led", "on")
    assert v is True and ok is True and dev.sets[-1] == ("101", True)
    v, _ = core.set_setting("led", "off")
    assert v is False and dev.sets[-1] == ("101", False)
    v, _ = core.set_setting("volume", "50")
    assert v == 50 and dev.sets[-1] == ("160", 50)
    v, _ = core.set_setting("nightvision", "ir_mode")
    assert v == "ir_mode" and dev.sets[-1] == ("124", "ir_mode")


def test_mjpeg_stream_splits_multipart_frames(home, monkeypatch):
    jpg = b"\xff\xd8\xff" + b"PIXELDATA" + b"\xff\xd9"
    payload = b"preamble" + jpg + b"between" + jpg + b"trailer"

    class FakeStdout:
        def __init__(self, d):
            self.d, self.i = d, 0

        def read(self, n):
            if self.i >= len(self.d):
                return b""
            chunk = self.d[self.i:self.i + n]
            self.i += n
            return chunk

    class FakePopen:
        def __init__(self, *a, **k):
            self.stdout = FakeStdout(payload)

        def kill(self):
            pass

        def wait(self):
            pass

    monkeypatch.setattr(core, "_dev", lambda camera="": (FakeDev(), core.load_cameras()["w1"]))
    monkeypatch.setattr(core, "_ensure_rtsp", lambda d, c: None)
    monkeypatch.setattr(core.subprocess, "Popen", FakePopen)

    parts = list(core.mjpeg_stream())
    assert len(parts) == 2
    for p in parts:
        assert p.startswith(b"--w1frame")
        assert b"Content-Type: image/jpeg" in p
        assert jpg in p


class SeedDev:
    """A fake tinytuya device whose datapoints can be seeded and written."""
    def __init__(self, dps):
        self._dps = dict(dps)
        self.sets = []

    def set_value(self, dp, v):
        self.sets.append((dp, v))
        self._dps[dp] = v
        return {"dps": {dp: v}}

    def status(self):
        return {"dps": self._dps}


def test_set_setting_json_preserves_other_keys(home, monkeypatch):
    dev = SeedDev({"241": '{"mic_switch": true, "pre_record": true, "time_format": 0}'})
    monkeypatch.setattr(core, "_dev", lambda camera="": (dev, core.load_cameras()["w1"]))
    v, ok = core.set_setting("mic", "off")
    assert v is False and ok is True
    dp, written = dev.sets[-1]
    assert dp == "241"
    blob = json.loads(written)
    assert blob["mic_switch"] is False
    assert blob["pre_record"] is True and blob["time_format"] == 0  # untouched


def test_set_setting_action_reboot(home, monkeypatch):
    dev = SeedDev({})
    monkeypatch.setattr(core, "_dev", lambda camera="": (dev, core.load_cameras()["w1"]))
    v, ok = core.set_setting("reboot", "on")
    assert v is True and dev.sets[-1] == ("162", True)


def test_set_setting_osd_is_str(home, monkeypatch):
    dev = SeedDev({})
    monkeypatch.setattr(core, "_dev", lambda camera="": (dev, core.load_cameras()["w1"]))
    core.set_setting("osd", "1")
    assert dev.sets[-1] == ("240", "1")


def test_status_decodes_blobs_and_sd(home, monkeypatch):
    dps = {"241": '{"mic_switch": true}',
           "247": '{"pet_detection": true, "vehicle_detection": false}',
           "109": "62320912|28246992|34073920", "110": 1, "106": "2"}
    monkeypatch.setattr(core, "_dev", lambda camera="": (SeedDev(dps), core.load_cameras()["w1"]))
    s = core.status()
    assert s["mic"] is True
    assert s["pet_detection"] is True and s["vehicle_detection"] is False
    assert s["motion_sensitivity"] == "2"
    assert s["sd"]["total_gb"] == 59.4 and s["sd"]["free_gb"] == 32.5


def test_motion_score_stream(home, monkeypatch):
    frames = b"\x00\x00\x00\x00" + b"\xff\xff\xff\xff" + b"\xff\xff\xff\xff"  # 3x (2x2)

    class FakeStdout:
        def __init__(self, d):
            self.d, self.i = d, 0

        def read(self, n):
            if self.i >= len(self.d):
                return b""
            chunk = self.d[self.i:self.i + n]
            self.i += n
            return chunk

    class FakePopen:
        def __init__(self, *a, **k):
            self.stdout = FakeStdout(frames)

        def kill(self):
            pass

        def wait(self):
            pass

    monkeypatch.setattr(core, "_dev", lambda camera="": (SeedDev({}), core.load_cameras()["w1"]))
    monkeypatch.setattr(core, "_ensure_rtsp", lambda d, c: None)
    monkeypatch.setattr(core.subprocess, "Popen", FakePopen)
    scores = list(core.motion_score_stream(w=2, h=2))
    assert scores == [1.0, 0.0]   # black->white = max diff, then no change
