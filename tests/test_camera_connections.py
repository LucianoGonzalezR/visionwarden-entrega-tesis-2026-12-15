import json
import sqlite3
import subprocess

import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend import api, capture, camera_connections as connections
from backend import camera_credentials as credentials, camera_service as service
from backend import database as db
from backend.rtsp_probe import probe

PASSWORD = "example:@/ ?#%ñ"


def spec(**changes):
    return dict(type="rtsp", mode="quick", host="camera.local", username="viewer", **changes)


def result(connected=True, camera_id=None):
    return dict(connected=connected, camera_id=camera_id, video_available=connected,
                width=480 if connected else None, height=270 if connected else None,
                latency_ms=10 if connected else None, error_code=None if connected else "NO_VIDEO_FRAME")


@pytest.fixture
def vault(monkeypatch):
    data = {}
    monkeypatch.setattr(credentials, "get_password", lambda reference: data.get(reference))
    monkeypatch.setattr(credentials, "set_password", lambda reference, password: data.__setitem__(reference, password))
    monkeypatch.setattr(credentials, "delete_password", lambda reference: data.pop(reference, None))
    return data


@pytest.fixture
def client(tmp_path, monkeypatch, vault):
    capture.capture_service.stop()
    monkeypatch.setattr(db, "DB_FILE", tmp_path / "test.sqlite3")
    monkeypatch.setattr(api, "probe_url", lambda url, camera_id=None: result(camera_id=camera_id))
    with TestClient(api.app) as client:
        yield client


def create(client, password=PASSWORD):
    response = client.post("/api/cameras", json=dict(name="Test", position=2,
        enabled=False, connection=spec(password=password)))
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.parametrize("host,expected", [("192.168.0.175", "192.168.0.175"),
    ("CAMERA.local", "CAMERA.local"), ("[2001:db8::1]", "2001:db8::1"),
    ("::1", "::1")])
def test_quick_hosts(host, expected):
    config = connections.normalize(connections.RTSPConnection(**{**spec(), "host": host}))
    assert config["host"] == expected and config["port"] == 554
    assert config["path"] == connections.QUICK_PATH


@pytest.mark.parametrize("changes", [dict(host="999.1.1.1"), dict(host="bad/host"),
    dict(host="bad@host"), dict(host="-host"), dict(port=0), dict(port=65536),
    dict(path="/other"), dict(url="rtsp://host/live"), dict(host=""), dict(host="a..b")])
def test_invalid_quick(changes):
    with pytest.raises(ValueError):
        connections.normalize(connections.RTSPConnection(**{**spec(), **changes}))


@pytest.mark.parametrize("url", ["http://host/live", "rtsp://u:p@host/live",
    "rtsp://host:0/live", "rtsp://host:65536/live", "rtsp://host:bad/live",
    "rtsp://host:/live", "rtsp://host/live#fragment", "rtsp://bad host/live",
    "rtsp://host/live?password=secret", "rtsp://[broken/live"])
def test_invalid_advanced(url):
    with pytest.raises(ValueError):
        connections.normalize(connections.RTSPConnection(mode="advanced", url=url))


def test_advanced_special_password():
    config = connections.normalize(connections.RTSPConnection(mode="advanced",
        url="rtsps://[2001:db8::1]:8554/custom?channel=2", username="user@/"))
    url = connections.authenticated_url(config, PASSWORD)
    assert url.startswith("rtsps://user%40%2F:example%3A%40%2F%20%3F%23%25%C3%B1@[")
    assert url.endswith(":8554/custom?channel=2")
    assert PASSWORD not in json.dumps(config)


def test_persistence_patch_rotation_and_delete(client, vault):
    camera = create(client)
    camera_id = camera["id"]
    assert camera["connection"]["password_configured"] is True
    row = db.get_camera(camera_id)
    old_ref = row["credential_ref"]
    assert vault[old_ref] == PASSWORD
    assert PASSWORD.encode("utf-8") not in db.DB_FILE.read_bytes()
    assert "password" not in camera["connection"]
    assert "credential_ref" not in camera
    client.patch(f"/api/cameras/{camera_id}", json={"name": "Updated"})
    assert vault == {old_ref: PASSWORD}
    response = client.patch(f"/api/cameras/{camera_id}", json={"connection": spec()})
    assert response.status_code == 200
    assert db.get_camera(camera_id)["credential_ref"] == old_ref
    response = client.patch(f"/api/cameras/{camera_id}", json={"connection": spec(password="replacement")})
    assert response.status_code == 200
    new_ref = db.get_camera(camera_id)["credential_ref"]
    assert new_ref != old_ref and new_ref.rsplit("/", 1)[0] == old_ref.rsplit("/", 1)[0]
    assert vault == {new_ref: "replacement"}
    assert client.delete(f"/api/cameras/{camera_id}").status_code == 204
    assert not vault


def test_clear_and_empty_password(client, vault):
    camera_id = create(client)["id"]
    client.patch(f"/api/cameras/{camera_id}", json={"connection": spec(password="")})
    assert connections.existing_password(db.get_camera(camera_id)) == PASSWORD
    response = client.patch(f"/api/cameras/{camera_id}", json={"connection": spec(clear_password=True)})
    assert response.json()["connection"]["password_configured"] is False
    assert not vault


def test_anonymous_camera(client, vault):
    camera = client.post("/api/cameras", json={"name": "Anonymous", "position": 2,
        "enabled": False, "connection": {"mode": "quick", "host": "camera.local"}})
    assert camera.status_code == 201
    assert not camera.json()["connection"]["password_configured"] and not vault


def test_legacy_read_and_voluntary_migration(client, monkeypatch, vault):
    monkeypatch.setenv("VISIONWARDEN_RTSP_URL", "rtsp://viewer:legacy%40secret@camera.local:554/Streaming/Channels/101")
    monkeypatch.setattr(capture.capture_service, "sync_from_database", lambda: None)
    response = client.get("/api/cameras/1")
    assert response.json()["connection"]["type"] == "legacy"
    assert "legacy%40secret" not in response.text and "legacy@secret" not in response.text
    assert db.get_camera(1)["source_url"] == "env:VISIONWARDEN_RTSP_URL"
    client.patch("/api/cameras/1", json={"location": "New"})
    assert db.get_camera(1)["source_url"] == "env:VISIONWARDEN_RTSP_URL"
    response = client.patch("/api/cameras/1", json={"connection": spec()})
    assert response.status_code == 200
    assert connections.existing_password(db.get_camera(1)) == "legacy@secret"
    assert db.get_camera(1)["source_url"] == ""


def test_connection_failure_retains_old_config(client, monkeypatch, vault):
    camera_id = create(client)["id"]
    old = db.get_camera(camera_id)
    monkeypatch.setattr(api, "probe_url", lambda *_: result(False))
    response = client.patch(f"/api/cameras/{camera_id}", json={"connection": spec(password="wrong")})
    assert response.status_code == 409
    assert db.get_camera(camera_id) == old
    assert vault == {old["credential_ref"]: PASSWORD}


def test_conflict_compensates_vault(client, vault):
    create(client)
    old = dict(vault)
    response = client.post("/api/cameras", json=dict(name="Duplicate", position=2,
        connection=spec(password="new-secret")))
    assert response.status_code == 409
    assert vault == old
    with db.connection() as con:
        assert con.execute("SELECT COUNT(*) FROM credential_cleanup").fetchone()[0] == 0


def test_vault_failure_preserves_sqlite(client, monkeypatch):
    camera_id = create(client)["id"]
    old = db.get_camera(camera_id)
    def failed(*_):
        raise credentials.CredentialError()
    monkeypatch.setattr(credentials, "set_password", failed)
    response = client.patch(f"/api/cameras/{camera_id}", json={"connection": spec(password="other")})
    assert response.status_code == 503
    assert db.get_camera(camera_id) == old


def test_recovery_cleanup_preserves_referenced_password(client, vault, monkeypatch):
    camera_id = create(client)["id"]
    ref = db.get_camera(camera_id)["credential_ref"]
    vault["staged"] = "not-committed"
    with db.connection() as con:
        con.executemany("INSERT INTO credential_cleanup VALUES (?)", [(ref,), ("staged",)])
    service.cleanup_credentials()
    assert vault == {ref: PASSWORD}


def test_deferred_cleanup_retried(client, vault, monkeypatch):
    camera_id = create(client)["id"]
    old_delete = credentials.delete_password
    def failed(*_):
        raise credentials.CredentialError()
    monkeypatch.setattr(credentials, "delete_password", failed)
    assert client.delete(f"/api/cameras/{camera_id}").status_code == 204
    with db.connection() as con:
        assert con.execute("SELECT COUNT(*) FROM credential_cleanup").fetchone()[0] == 1
    monkeypatch.setattr(credentials, "delete_password", old_delete)
    service.cleanup_credentials()
    assert not vault


def test_draft_uses_saved_password_without_writes(client, monkeypatch, vault):
    camera_id = create(client)["id"]
    old = db.get_camera(camera_id)
    seen = []
    def test_url(url, camera_id=None):
        seen.append(url)
        return result(camera_id=camera_id)
    monkeypatch.setattr(api, "probe_url", test_url)
    for endpoint in ("/api/cameras/test-connection", "/api/rtsp/test-connection"):
        response = client.post(endpoint, json=dict(camera_id=camera_id, connection=spec()))
        assert response.status_code == 200 and response.json()["connected"] is True
        assert PASSWORD not in response.text
    assert "%C3%B1" in seen[0]
    assert db.get_camera(camera_id) == old and len(vault) == 1
    assert not db.list_events()


def test_safe_validation_and_legacy_source(client):
    response = client.post("/api/cameras", json=dict(name="Invalid", position=2,
        connection={**spec(password=PASSWORD), "port": "bad"}))
    assert response.status_code == 422 and PASSWORD not in response.text
    db.update_camera(1, source_url="rtsp://user:old-secret@camera.local/live")
    assert "old-secret" not in client.get("/api/cameras/1").text
    db.update_camera(1, source_url="rtsp://camera.local/live?token=old-secret")
    assert "old-secret" not in client.get("/api/cameras/1").text


@pytest.mark.parametrize("url", ["rtsp://camera.local/custom?channel=2", "rtsp://CAMERA.local", "rtsps://[2001:db8::1]/custom"])
def test_advanced_preserves_frontend_href(url):
    config = connections.normalize(connections.RTSPConnection(mode="advanced", url=url))
    assert config["url"] == url


def test_draft_failure_does_not_change_monitor_or_storage(client, monkeypatch, vault):
    camera_id = create(client)["id"]
    old = db.get_camera(camera_id)
    state = api.runtime.status()
    monkeypatch.setattr(api, "probe_url", lambda *args: result(False))
    response = client.post("/api/cameras/test-connection", json={"camera_id": camera_id, "connection": spec(password="wrong")})
    assert response.status_code == 200 and response.json()["connected"] is False
    assert db.get_camera(camera_id) == old and api.runtime.status() == state
    assert vault == {old["credential_ref"]: PASSWORD}


def test_metadata_edit_while_monitoring_retains_capture(client, monkeypatch):
    monkeypatch.setattr(api.runtime, "is_busy", lambda: True)
    def unexpected_sync():
        raise AssertionError("Metadata must not restart capture")
    monkeypatch.setattr(capture.capture_service, "sync_from_database", unexpected_sync)
    assert client.patch("/api/cameras/1", json={"name": "Updated"}).status_code == 200
    assert client.patch("/api/cameras/1", json={"connection": spec()}).status_code == 409
    assert client.patch("/api/cameras/1", json={"enabled": False}).status_code == 409


def test_openapi_and_local_guard(client):
    schema = client.get("/openapi.json").json()
    props = schema["components"]["schemas"]["RTSPConnection"]["properties"]
    assert {"type", "mode", "host", "port", "path", "url", "username", "password"} <= props.keys()
    assert schema["components"]["schemas"]["ConnectionTestResult"]["properties"]["connected"]["type"] == "boolean"
    assert client.post("/api/cameras/test-connection", json={"connection": spec()}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.get("/api/health", headers={"Host": "evil.example"}).status_code == 403


def test_schema_upgrade_idempotent_preserves_data(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_FILE", tmp_path / "old.sqlite3")
    db.init_db()
    db.update_settings(notification_email="test@example.org")
    db.update_preferences(show_keypoints=False)
    event = db.start_event(1, .9)
    db.set_event_status(event["id"], "ASSISTED")
    with db.connection() as con:
        con.execute("ALTER TABLE cameras DROP COLUMN connection_json")
        con.execute("ALTER TABLE cameras DROP COLUMN credential_ref")
        con.execute("DROP TABLE credential_cleanup")
    db.init_db()
    backups = list(tmp_path.glob("*.backup_*"))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as con:
        assert con.execute("SELECT status FROM fall_events").fetchone()[0] == "ASSISTED"
    db.init_db()
    assert len(list(tmp_path.glob("*.backup_*"))) == 1
    assert db.get_event(event["id"])["status_source"] == "MANUAL"
    assert db.get_settings()["notification_email"] == "test@example.org"
    assert db.get_preferences()["show_keypoints"] is False
    assert db.get_camera(1)["source_url"] == "env:VISIONWARDEN_RTSP_URL"


@pytest.mark.parametrize("opened,has_frame,connected,error", [(True, True, True, None),
    (False, False, False, "CONNECTION_FAILED"), (True, False, False, "NO_VIDEO_FRAME")])
def test_actual_probe_with_simulated_capture(opened, has_frame, connected, error):
    class Camera:
        released = False
        def isOpened(self): return opened
        def read(self): return has_frame, np.zeros((10, 20, 3), dtype=np.uint8) if has_frame else None
        def release(self): self.released = True
    camera = Camera()
    value = probe("rtsp://example.invalid/live", lambda _: camera)
    assert value["connected"] is connected and value["error_code"] == error
    assert camera.released


def test_probe_timeout_and_secret_private_stdin(monkeypatch):
    def timeout(args, **kwargs):
        assert PASSWORD not in " ".join(args)
        assert PASSWORD in json.loads(kwargs["input"])
        assert kwargs["stderr"] == subprocess.DEVNULL and kwargs["timeout"] == 6.5
        raise subprocess.TimeoutExpired(args, 6.5)
    monkeypatch.setattr(subprocess, "run", timeout)
    response = capture.probe_url("rtsp://u:" + PASSWORD + "@host/live")
    assert response["error_code"] == "TIMEOUT" and PASSWORD not in json.dumps(response)
