import pytest
import time
import numpy as np


@pytest.fixture(autouse=True)
def isolate_real_camera(monkeypatch, tmp_path, request):
    from backend import database as db
    from backend import capture
    from backend.runtime import runtime
    from backend.event_retention import retention
    from backend import smtp_settings
    monkeypatch.setattr(smtp_settings,'list_references',lambda:set())
    from backend import gmail_oauth
    gmail_oauth.cancel_authorization()
    assert gmail_oauth.wait_authorization()
    gmail_oauth.clear_cache()
    monkeypatch.setattr(gmail_oauth,'_job',None)
    monkeypatch.setattr(gmail_oauth,'list_references',lambda:set())
    from backend import mail_sender
    monkeypatch.setattr(mail_sender,'_setup_requested',False)
    from fastapi.testclient import TestClient
    # Existing functional tests use an authorized local client. Security tests
    # explicitly clear these headers/cookies to exercise unauthenticated callers.
    original_enter = TestClient.__enter__
    def authenticated_enter(client):
        original_enter(client)
        response = client.post('/api/session', headers={'X-VisionWarden-Bootstrap': '1'})
        assert response.status_code == 200
        client.headers['X-VisionWarden-Session'] = response.json()['session_token']
        return client
    monkeypatch.setattr(TestClient, '__enter__', authenticated_enter)
    retention.stop()
    # Lifecycle diagnostics can run before a test's own database fixture.
    monkeypatch.setattr(db, 'DB_FILE', tmp_path / 'isolated.sqlite3')
    runtime.stop()
    capture.capture_service.stop()
    runtime.clear()
    capture.capture_service.clear()
    runtime._model = None
    class FakeCamera:
        def __init__(self): self.closed = False
        def isOpened(self): return not self.closed
        def set(self, *args): pass
        def read(self):
            time.sleep(.025)
            return True, np.full((90,160,3),80,dtype=np.uint8)
        def release(self): self.closed = True
    if request.node.name != 'test_open_rtsp_without_optional_logging_api':
        monkeypatch.setattr(capture, 'open_rtsp', lambda url: FakeCamera())
    # No tests connect to the user's physical camera or read its credentials.
    monkeypatch.setenv("VISIONWARDEN_RTSP_URL", "")
    monkeypatch.setenv("VISIONWARDEN_LOG_MODE", "normal")
    yield
    # Retained workers emit lifecycle logs even when stopped. Clear them while
    # this test's temporary profile and fake camera provider are still active;
    # otherwise the next test receives those logs in its own input directory.
    retention.stop()
    runtime.stop()
    capture.capture_service.stop()
    runtime.clear()
    capture.capture_service.clear()
    runtime._model = None
    from backend import operational_logs
    operational_logs.close()
