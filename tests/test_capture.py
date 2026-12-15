"""Pruebas sin cámara física ni modelo IA."""
import time

import cv2
import numpy as np
from fastapi.testclient import TestClient

from backend import database as db
from backend import capture
from backend.api import app


class FakeRTSP:
    def __init__(self):
        self.closed = False
        self.frame = np.full((270, 480, 3), 80, dtype=np.uint8)

    def isOpened(self):
        return not self.closed

    def read(self):
        time.sleep(.025)
        return True, self.frame.copy()

    def set(self, *_):
        return True

    def release(self):
        self.closed = True


def test_open_rtsp_without_optional_logging_api(monkeypatch):
    """OpenCV 5 can expose VideoCapture without the old setLogLevel API."""
    monkeypatch.delattr(cv2, 'setLogLevel', raising=False)
    calls = []

    def open_camera(*args):
        calls.append(args)
        return FakeRTSP()

    monkeypatch.setattr(cv2, 'VideoCapture', open_camera)
    for bounded in (False, True):
        camera = capture.open_rtsp('rtsp://example.invalid/live', bounded=bounded)
        try:
            assert camera.isOpened()
            ok, frame = camera.read()
            assert ok and frame is not None
        finally:
            camera.release()
    assert len(calls) == 2


def test_preview_independent_from_ai(tmp_path, monkeypatch):
    capture.capture_service.stop()
    monkeypatch.setattr(db, 'DB_FILE', tmp_path/'visionwarden.sqlite3')
    monkeypatch.setenv('VISIONWARDEN_RTSP_URL', 'rtsp://fake.invalid/stream')
    monkeypatch.setattr(capture, 'open_rtsp', lambda url: FakeRTSP())
    with TestClient(app) as client:
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            camera = client.get('/api/cameras').json()[0]
            if camera['video_available']:
                break
            time.sleep(.03)
        assert camera['video_available'] is True
        assert camera['capture_status'] == 'CONNECTED'
        assert camera['analysis_status'] == 'STOPPED'
        image = client.get('/api/cameras/1/snapshot.jpg')
        assert image.status_code == 200
        assert image.content.startswith(b'\xff\xd8\xff')
        assert cv2.imdecode(np.frombuffer(image.content, dtype=np.uint8), cv2.IMREAD_COLOR).shape[:2] == (270,480)
        result = client.post('/api/cameras/1/test').json()
        assert result['connected'] is True
        assert result['video_available'] is True
        # Deshabilitar cámara no implica procesamiento ni eventos.
        updated = client.patch('/api/cameras/1', json={'enabled':False}).json()
        assert updated['capture_status'] == 'DISABLED'
        assert client.get('/api/cameras/1/snapshot.jpg').status_code == 409
    assert capture.capture_service.status()['capture_status'] == 'STOPPED'


def test_test_connection_other_camera(tmp_path, monkeypatch):
    capture.capture_service.stop()
    monkeypatch.setattr(db, 'DB_FILE', tmp_path/'visionwarden.sqlite3')
    monkeypatch.setenv('VISIONWARDEN_RTSP_URL', '')
    monkeypatch.setattr(capture, 'open_rtsp', lambda url: FakeRTSP())
    from backend.rtsp_probe import probe
    monkeypatch.setattr(capture, 'probe_url', lambda url, camera_id=None: dict(
        camera_id=camera_id, **probe(url, lambda _: FakeRTSP())))
    with TestClient(app) as client:
        camera = client.post('/api/cameras', json={
            'name':'Pasillo', 'location':'Entrada',
            'source_url':'rtsp://example.invalid/stream', 'position':2,
            'enabled':False,
        }).json()
        test = client.post(f"/api/cameras/{camera['id']}/test")
        assert test.status_code == 200
        result = test.json()
        assert result['connected'] is True
        assert result['width'] == 480 and result['height'] == 270
        assert 'source_url' not in result and 'password' not in result
        assert client.post('/api/cameras/999/test').status_code == 404


def test_stop_monitoring_does_not_stop_preview(tmp_path, monkeypatch):
    """Contrato Start/Stop verificado con detector simulado, RTSP sin hardware."""
    import threading
    from backend.runtime import runtime, CameraRuntime

    capture.capture_service.stop()
    monkeypatch.setattr(db, 'DB_FILE', tmp_path/'visionwarden.sqlite3')
    monkeypatch.setenv('VISIONWARDEN_RTSP_URL', 'rtsp://fake.invalid/stream')
    monkeypatch.setattr(capture, 'open_rtsp', lambda url: FakeRTSP())

    def fake_ai_loop(self):
        with self._lock:
            self._status = 'RUNNING'
        while not self._stop.wait(.02):
            pass
        with self._lock:
            self._status = 'STOPPED'
            self._stop.clear()

    monkeypatch.setattr(CameraRuntime, '_run', fake_ai_loop)
    with TestClient(app) as client:
        started = client.post('/api/monitor/start')
        assert started.status_code == 200
        deadline = time.monotonic()+2
        while time.monotonic() < deadline:
            state=client.get('/api/cameras/1').json()
            if state['analysis_status']=='RUNNING' and state['video_available']:
                break
            time.sleep(.025)
        assert state['analysis_status']=='RUNNING'
        assert state['video_available'] is True
        assert client.post('/api/monitor/stop').status_code == 200
        camera = client.get('/api/cameras/1').json()
        assert camera['analysis_status']=='STOPPED'
        assert camera['video_available'] is True
        assert client.get('/api/cameras/1/snapshot.jpg').status_code == 200
