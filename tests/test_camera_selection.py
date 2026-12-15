"""A single selected camera survives SQLite ID changes; never fake multicamera."""
import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend import api, capture, database as db, camera_credentials as credentials
from backend.runtime import runtime, CameraRuntime


class Camera:
    def __init__(self):
        self.closed = False

    def isOpened(self):
        return not self.closed

    def read(self):
        time.sleep(.02)
        return True, np.full((90, 160, 3), 80, dtype=np.uint8)

    def set(self, *_):
        pass

    def release(self):
        self.closed = True


@pytest.fixture
def client(tmp_path, monkeypatch):
    capture.capture_service.stop()
    monkeypatch.setattr(db, 'DB_FILE', tmp_path / 'cameras.sqlite3')
    monkeypatch.setattr(capture, 'open_rtsp', lambda url: Camera())
    monkeypatch.setenv('VISIONWARDEN_RTSP_URL', 'rtsp://fake.invalid/live')
    with TestClient(api.app) as client:
        yield client


def create(client, position=1, enabled=True):
    response = client.post('/api/cameras', json={
        'name': 'Camera', 'position': position, 'enabled': enabled,
        'source_url': 'rtsp://fake.invalid/live',
    })
    assert response.status_code == 201, response.text
    return response.json()['id']


def wait_video(client, camera_id):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        camera = client.get(f'/api/cameras/{camera_id}').json()
        if camera['video_available']:
            return camera
        time.sleep(.025)
    raise AssertionError('Selected camera did not produce video')


def test_delete_recreate_repeatedly_and_report_real_id(client):
    previous_id = 1
    for _ in range(3):
        assert client.delete(f'/api/cameras/{previous_id}').status_code == 204
        assert client.get('/api/monitor/status').json()['camera_id'] is None
        assert not capture.capture_service.status()['video_available']
        assert client.post('/api/monitor/start').status_code == 409
        camera_id = create(client)
        assert camera_id > previous_id
        camera = wait_video(client, camera_id)
        assert camera['position'] == 1 and camera['stream_supported'] is True
        assert camera['analysis_status'] == 'STOPPED'
        assert capture.capture_service.status()['camera_id'] == camera_id
        image = client.get(f'/api/cameras/{camera_id}/snapshot.jpg')
        assert image.status_code == 200 and image.content.startswith(b'\xff\xd8\xff')
        assert client.get(f'/api/cameras/{previous_id}/snapshot.jpg').status_code == 404
        assert client.post(f'/api/cameras/{camera_id}/test').json()['connected'] is True
        assert client.get('/api/overview').json()['monitoring']['camera_id'] == camera_id
        with client.websocket_connect('/ws/live') as ws:
            assert ws.receive_json()['monitoring']['camera_id'] == camera_id
        previous_id = camera_id


def test_both_created_cameras_supported_independent_of_position(client):
    client.delete('/api/cameras/1')
    first = create(client, position=4)
    second = create(client, position=1)
    wait_video(client, first)
    assert db.selected_camera_id() == first
    assert client.get(f'/api/cameras/{second}').json()['stream_supported'] is True
    wait_video(client, second)
    assert client.get(f'/api/cameras/{second}/snapshot.jpg').status_code == 200
    assert client.patch(f'/api/cameras/{first}', json={'enabled': False}).status_code == 200
    wait_video(client, second)
    assert db.selected_camera_id() == second
    assert client.get(f'/api/cameras/{first}').json()['video_available'] is False
    assert client.patch(f'/api/cameras/{first}', json={'enabled': True}).status_code == 200
    wait_video(client, first)
    assert db.selected_camera_id() == first


def test_deleting_active_uses_next_without_reusing_old_frame(client):
    second = create(client, position=2)
    wait_video(client, 1)
    event = db.start_event(1, .9)
    db.set_event_status(event['id'], 'ASSISTED')
    assert client.delete('/api/cameras/1').status_code == 204
    wait_video(client, second)
    assert capture.capture_service.latest_jpeg(1)[1] is None
    assert runtime.latest_frame(1)[1] is None
    historical = db.get_event(event['id'])
    assert historical['id'] == event['id'] and historical['status'] == 'ASSISTED'
    assert historical['camera_id'] is None  # Existing FK policy ON DELETE SET NULL.


def test_stream_uses_real_id_and_closes_when_selection_changes(client):
    client.delete('/api/cameras/1')
    camera_id = create(client)
    wait_video(client, camera_id)

    async def read_stream():
        response = await api.stream(camera_id)
        packet = await anext(response.body_iterator)
        assert packet.startswith(b'--frame\r\n') and b'\xff\xd8\xff' in packet
        db.update_camera(camera_id, enabled=False)
        with pytest.raises(StopAsyncIteration):
            await anext(response.body_iterator)

    asyncio.run(read_stream())


def fake_ai(monkeypatch):
    def run(self):
        with self._lock:
            self._status = 'RUNNING'
        while not self._stop.wait(.01):
            pass
        with self._lock:
            self._status = 'STOPPED'
            self._stop.clear()
    monkeypatch.setattr(CameraRuntime, '_run', run)


def test_monitor_recreated_camera_and_protect_active_selection(client, monkeypatch):
    client.delete('/api/cameras/1')
    active = create(client)
    other = create(client, position=2)
    wait_video(client, active)
    fake_ai(monkeypatch)
    response = client.post('/api/monitor/start')
    assert response.status_code == 200 and response.json()['camera_id'] == active
    assert client.delete(f'/api/cameras/{active}').status_code == 409
    assert client.patch(f'/api/cameras/{active}', json={'enabled': False}).status_code == 409
    assert client.patch(f'/api/cameras/{active}', json={'name': 'Updated'}).status_code == 200
    assert client.delete(f'/api/cameras/{other}').status_code == 409
    assert client.post('/api/monitor/stop').status_code == 200
    assert client.delete(f'/api/cameras/{other}').status_code == 204
    assert wait_video(client, active)['analysis_status'] == 'STOPPED'


def test_cannot_enable_older_camera_during_monitoring(client, monkeypatch):
    client.patch('/api/cameras/1', json={'enabled': False})
    selected = create(client, position=2)
    fake_ai(monkeypatch)
    client.post('/api/monitor/start')
    assert client.patch('/api/cameras/1', json={'enabled': True}).status_code == 409
    assert db.selected_camera_id() == selected
    client.post('/api/monitor/stop')


def test_recreation_with_structured_connection_and_windows_credentials(client, monkeypatch):
    vault = {}
    monkeypatch.setattr(credentials, 'get_password', lambda ref: vault.get(ref))
    monkeypatch.setattr(credentials, 'set_password', lambda ref, password: vault.__setitem__(ref, password))
    monkeypatch.setattr(credentials, 'delete_password', lambda ref: vault.pop(ref, None))
    previous_id = 1
    for _ in range(2):
        assert client.delete(f'/api/cameras/{previous_id}').status_code == 204
        assert not vault
        response = client.post('/api/cameras', json={
            'name': 'Secure camera', 'position': 1,
            'connection': {'type': 'rtsp', 'mode': 'quick', 'host': 'fake.invalid',
                           'username': 'viewer', 'password': 'synthetic@password'},
        })
        assert response.status_code == 201
        camera_id = response.json()['id']
        assert camera_id > previous_id
        assert wait_video(client, camera_id)['connection']['password_configured']
        assert capture.capture_service.status()['camera_id'] == camera_id
        assert 'synthetic%40password' in capture.resolved_url(db.get_camera(camera_id))
        previous_id = camera_id


def test_engine_logger_associates_event_with_recreated_camera(client, monkeypatch, tmp_path):
    client.delete('/api/cameras/1')
    camera_id = create(client)
    notifications = []
    monkeypatch.setattr(api.notifications, 'notify_event_async', notifications.append)

    class Logger:
        def __init__(self):
            self.folder = tmp_path / 'synthetic-session'
        def log_event(self, **kwargs): pass
        def close(self): pass

    def manager(**kwargs):
        # Execute the production DatabaseLogger adapter, not a substitute db write.
        kwargs['logger'].log_event(action='OPEN', track=SimpleNamespace(track_id=7),
            event_id=1, prob_fall=.9, torso_angle=90, event_elapsed=0)
        runtime.get(kwargs['logger'].camera_id)._stop.set()
        return SimpleNamespace()

    engine = SimpleNamespace(
        RealtimeLogger=Logger, load_classifier=lambda: (object(), [], .5),
        create_landmarker=lambda: SimpleNamespace(close=lambda: None),
        PerformanceMonitor=lambda folder: SimpleNamespace(close=lambda: None),
        PersonTrackManager=manager, cv2=cv2, mp=SimpleNamespace(),
    )
    monkeypatch.setattr('backend.runtime.importlib.import_module', lambda module: engine)
    response = client.post('/api/monitor/start')
    assert response.status_code == 200
    deadline = time.monotonic() + 2
    while runtime.has_live_threads() and time.monotonic() < deadline:
        time.sleep(.02)
    assert not runtime.has_live_threads()
    events = db.list_events()
    assert len(events) == 1 and events[0]['camera_id'] == camera_id
    assert notifications[0]['camera_id'] == camera_id
