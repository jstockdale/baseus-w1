"""Route tests for the Flask dashboard — core camera calls are faked."""
import os

import pytest

import w1_core as core
import w1_web as web


@pytest.fixture
def client():
    web.app.config.update(TESTING=True)
    return web.app.test_client()


def test_index_served(client):
    r = client.get("/")
    assert r.status_code == 200
    assert b"W1" in r.data


def test_status_ok(client, monkeypatch):
    monkeypatch.setattr(core, "status", lambda camera="": {"camera": "w1", "privacy": False})
    r = client.get("/api/status")
    assert r.status_code == 200
    assert r.get_json()["camera"] == "w1"


def test_status_error_is_500(client, monkeypatch):
    def boom(camera=""):
        raise RuntimeError("camera offline")
    monkeypatch.setattr(core, "status", boom)
    assert client.get("/api/status").status_code == 500


def test_recordings_json(client, monkeypatch):
    monkeypatch.setattr(core, "recordings", lambda: [{"name": "a.mkv", "size": 1, "mtime": "t"}])
    assert client.get("/api/recordings").get_json()[0]["name"] == "a.mkv"


def test_audit_json(client, monkeypatch):
    monkeypatch.setattr(core, "read_audit", lambda n=100: [{"tool": "camera_set"}])
    assert client.get("/api/audit").get_json()[0]["tool"] == "camera_set"


def test_set_writes_audit(client, monkeypatch):
    monkeypatch.setattr(core, "set_setting", lambda s, v, camera="": (True, True))
    logged = []
    monkeypatch.setattr(core, "write_audit", lambda *a, **k: logged.append(a))
    r = client.post("/api/set", json={"setting": "led", "value": "on"})
    assert r.status_code == 200
    assert r.get_json()["ok"] is True
    assert logged, "a web-sourced audit entry should be written"


def test_source_attribution(client, monkeypatch):
    monkeypatch.setattr(core, "set_setting", lambda s, v, camera="": (True, True))
    seen = []
    monkeypatch.setattr(core, "write_audit", lambda tool, args, ok, result, source: seen.append(source))
    client.post("/api/set", json={"setting": "led", "value": "on"})                        # no header
    client.post("/api/set", json={"setting": "led", "value": "on"}, headers={"X-W1-Actor": "dashboard"})
    assert seen == ["api", "web"]   # direct call = agent, dashboard header = human


def test_record_route(client, monkeypatch):
    monkeypatch.setattr(core, "record_clip", lambda secs: ("/x/w1-ts.mkv", 2048))
    monkeypatch.setattr(core, "write_audit", lambda *a, **k: None)
    r = client.post("/api/record", json={"seconds": 5})
    body = r.get_json()
    assert body["file"] == "w1-ts.mkv" and body["size"] == 2048


def test_missing_recording_404(client):
    assert client.get("/recordings/does-not-exist.mkv").status_code == 404


def test_playable_transcodes_then_caches(tmp_path, monkeypatch):
    rec = tmp_path / "recordings"
    rec.mkdir()
    (rec / "clip.mkv").write_bytes(b"fake-hevc")
    monkeypatch.setattr(core, "RECDIR", str(rec))
    monkeypatch.setattr(web, "PLAYDIR", str(rec / "_play"))

    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        with open(cmd[-1], "wb") as fh:          # write the tmp output ffmpeg would produce
            fh.write(b"\x00\x00\x00\x18ftypmp42")

        class R:
            returncode = 0
            stderr = b""
        return R()

    monkeypatch.setattr(web.subprocess, "run", fake_run)

    p1 = web._playable("clip.mkv")
    assert p1 and os.path.exists(p1) and p1.endswith(".mp4")
    assert len(calls) == 1

    p2 = web._playable("clip.mkv")               # cached — no second transcode
    assert p2 == p1
    assert len(calls) == 1

    assert web._playable("ghost.mkv") is None    # missing source


def test_motion_status_default_off(client):
    body = client.get("/api/motion").get_json()
    assert body["running"] is False
    assert body["events"] == []


def test_motion_start_then_stop(client, monkeypatch):
    calls = []
    monkeypatch.setattr(web.monitor, "start", lambda **k: calls.append(("start", k)))
    monkeypatch.setattr(web.monitor, "stop", lambda: calls.append(("stop",)))
    monkeypatch.setattr(core, "write_audit", lambda *a, **k: None)
    client.post("/api/motion", json={"enable": True, "sensitivity": "high", "auto_record": True})
    client.post("/api/motion", json={"enable": False})
    kinds = [c[0] for c in calls]
    assert "start" in kinds and "stop" in kinds


def test_motion_thumb_404(client):
    assert client.get("/motion/nope.jpg").status_code == 404


def test_on_motion_builds_event_with_thumb_and_clip(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "MOTIONDIR", str(tmp_path))
    monkeypatch.setattr(core, "snapshot_bytes", lambda camera="": b"\xff\xd8jpg\xff\xd9")
    monkeypatch.setattr(core, "record_clip", lambda secs: ("/rec/w1-clip.mkv", 1234))
    monkeypatch.setattr(core, "write_audit", lambda *a, **k: None)
    m = web.MotionMonitor()
    m.auto_record = True
    m._on_motion(0.42)
    ev = m.events[0]
    assert ev["score"] == 0.42
    assert ev["thumb"] and os.path.exists(os.path.join(str(tmp_path), ev["thumb"]))
    assert ev["clip"] == "w1-clip.mkv"
