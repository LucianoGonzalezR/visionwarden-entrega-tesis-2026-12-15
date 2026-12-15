"""Real worker/capture orchestration with simulated RTSP, poses and notifications."""
import asyncio
from collections import deque
import threading
import time
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend import api, capture, database as db, camera_credentials as credentials
from backend.runtime import runtime, CameraRuntime


def until(condition, seconds=4):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        if condition():return
        time.sleep(.02)
    raise AssertionError('Expected multicamera state not reached')


@pytest.fixture
def setup(tmp_path,monkeypatch):
    monkeypatch.setattr(db,'DB_FILE',tmp_path/'multi.sqlite3')
    monkeypatch.setenv('VISIONWARDEN_RTSP_URL','rtsp://fake.invalid/one')
    monkeypatch.setenv('VISIONWARDEN_VIDEO_MODE','clean')
    monkeypatch.setattr(credentials,'list_references',lambda:set())
    state={'one':True,'two':True}
    opened=[]
    class Camera:
        def __init__(self,key):self.key=key;self.closed=False;opened.append(self)
        def isOpened(self):return not self.closed and state[self.key]
        def read(self):
            time.sleep(.025)
            return (True,np.full((90,160,3),40 if self.key=='one' else 180,dtype=np.uint8)) if self.isOpened() else (False,None)
        def set(self,*args):pass
        def release(self):self.closed=True
    monkeypatch.setattr(capture,'open_rtsp',lambda url:Camera('two' if url.endswith('/two') else 'one'))
    sent=[]
    monkeypatch.setattr(api.notifications,'notify_event_async',sent.append)
    landmarks=[]; managers=[]; model_loads=[]
    class Landmarker:
        def __init__(self):self.timestamps=[];self.tags=set();self.closed=False;landmarks.append(self)
        def detect_for_video(self,image,timestamp):
            self.timestamps.append(timestamp)
            tag=int(image.data.mean());self.tags.add(tag)
            return SimpleNamespace(pose_landmarks=[SimpleNamespace(tag=tag)])
        def close(self):self.closed=True
    class Manager:
        def __init__(self,**kwargs):
            self.logger=kwargs['logger'];self.classifier=kwargs['classifier'];self.threshold=kwargs['threshold']
            self.history=deque();self.person=None;managers.append(self)
        def update(self,**kwargs):
            if not kwargs['candidates']:return []
            self.history.append(kwargs['candidates'][0]['tag'])
            if self.person is None:
                self.person=SimpleNamespace(track_id=1,visible=True,missing_frames=0,prob_fall=.8,
                    pose_quality={'accepted':True},event_manager=SimpleNamespace(
                        current_state=lambda now:dict(active=True,event_id=1,elapsed=1)))
                self.logger.log_event(action='OPEN',track=self.person,event_id=1,prob_fall=.8,torso_angle=35,event_elapsed=0)
            return []  # No overlay needed; preserve the production runtime loop.
        def active_tracks(self):return [self.person] if self.person else []
    class Performance:
        @staticmethod
        def update(monitor,**kwargs):
            monitor.latest=dict(processed_fps=30,rtsp_status='CONNECTED',people=1)
            return monitor.latest
    model=object()
    def load():model_loads.append(1);return model,list(range(170)),.43
    engine=SimpleNamespace(load_classifier=load,create_landmarker=Landmarker,PersonTrackManager=Manager,
        PerformanceMonitor=Performance,PROCESS_WIDTH=960,cv2=cv2,
        mp=SimpleNamespace(Image=lambda **kwargs:SimpleNamespace(**kwargs),ImageFormat=SimpleNamespace(SRGB=1)),
        raw_pose_from_landmarks=lambda **kwargs:dict(pose_index_frame=0,tag=kwargs['landmarks'].tag))
    monkeypatch.setattr('backend.runtime.importlib.import_module',lambda name:engine)
    with TestClient(api.app) as client:
        response=client.post('/api/cameras',json={'name':'Second','position':2,'source_url':'rtsp://fake.invalid/two'})
        assert response.status_code==201
        second=response.json()['id']
        until(lambda:all(c['video_available'] for c in client.get('/api/cameras').json()))
        yield SimpleNamespace(client=client,state=state,second=second,opened=opened,sent=sent,
                              landmarks=landmarks,managers=managers,loads=model_loads)


def test_two_independent_clean_streams_and_connection_tests(setup):
    client=setup.client
    images=[]
    for camera_id in (1,setup.second):
        response=client.get(f'/api/cameras/{camera_id}/snapshot.jpg')
        assert response.status_code==200
        images.append(cv2.imdecode(np.frombuffer(response.content,dtype=np.uint8),cv2.IMREAD_COLOR).mean())
        assert client.post(f'/api/cameras/{camera_id}/test').json()['connected']
    assert images[1]-images[0]>100
    assert not setup.landmarks and not setup.sent
    assert len([c for c in setup.opened if not c.closed])==2


def test_global_ai_separate_pose_tracking_timestamps_and_events(setup):
    client=setup.client
    assert client.post('/api/monitor/start').status_code==200
    until(lambda:len(db.list_events())==2)
    status=client.get('/api/monitor/status').json()
    assert status['monitoring_enabled'] and status['running_cameras']==2
    assert set(status['camera_ids'])=={1,setup.second}
    assert len(set(c['session_id'] for c in status['cameras']))==2
    assert len(set(event['id'] for event in db.list_events()))==2
    assert {event['camera_id'] for event in db.list_events()}=={1,setup.second}
    assert {event['camera_id'] for event in setup.sent}=={1,setup.second}
    assert len(set(id(m.classifier) for m in setup.managers))==1 and len(setup.loads)==1
    assert all(m.threshold==.43 for m in setup.managers)
    assert len(set(id(m.history) for m in setup.managers))==2
    until(lambda:all(len(landmark.timestamps)>3 for landmark in setup.landmarks))
    assert all(all(a<b for a,b in zip(l.timestamps,l.timestamps[1:])) for l in setup.landmarks)
    assert {tuple(l.tags) for l in setup.landmarks}=={(40,),(180,)}
    assert client.post('/api/monitor/stop').status_code==200
    assert not runtime.has_live_threads() and all(l.closed for l in setup.landmarks)
    assert all(c['video_available'] for c in client.get('/api/cameras').json())


def test_camera_disconnect_and_reconnect_do_not_stop_other_camera(setup):
    client=setup.client;client.post('/api/monitor/start')
    until(lambda:len(db.list_events())==2)
    event=next(e for e in db.list_events() if e['camera_id']==setup.second)
    db.set_event_status(event['id'],'ASSISTED')
    first_seq=capture.capture_service.status(1)['capture_frame_seq']
    setup.state['two']=False
    until(lambda:not capture.capture_service.status(setup.second)['video_available'])
    until(lambda:runtime.camera_status(setup.second).get('observation_available') is False,seconds=5)
    assert capture.capture_service.status(1)['capture_frame_seq']>first_seq
    assert client.get('/api/monitor/status').json()['status']=='RUNNING'
    assert db.get_event(event['id'])['status']=='ASSISTED'
    setup.state['two']=True
    until(lambda:capture.capture_service.status(setup.second)['video_available'])
    until(lambda:runtime.camera_status(setup.second).get('observation_available') is True)
    assert len(setup.loads)==1


def test_unobserved_automatic_event_becomes_unknown_only_for_affected_camera(setup):
    setup.client.post('/api/monitor/start');until(lambda:len(db.list_events())==2)
    setup.state['two']=False
    until(lambda:any(e['camera_id']==setup.second and e['status']=='UNKNOWN' for e in db.list_events()),seconds=5)
    assert next(e for e in db.list_events() if e['camera_id']==1)['status']=='FALL_DETECTED'


def test_pose_failure_is_isolated_and_preserves_clean_video(setup,monkeypatch):
    original=CameraRuntime._run
    def run(self):
        if self._camera_id==setup.second:
            with self._lock:self._status='ERROR';self._error='Synthetic isolated error'
        else:original(self)
    monkeypatch.setattr(CameraRuntime,'_run',run)
    setup.client.post('/api/monitor/start')
    until(lambda:runtime.camera_status(1)['status']=='RUNNING')
    status=setup.client.get('/api/monitor/status').json()
    assert status['status']=='RUNNING' and status['failed_cameras']==1
    assert setup.client.get(f'/api/cameras/{setup.second}/snapshot.jpg').status_code==200


def test_multicamera_reset_stops_every_worker_without_disabling_cleanup(setup):
    setup.client.post('/api/monitor/start');until(lambda:len(db.list_events())==2)
    response=setup.client.post('/api/maintenance/reset',json={'confirmation':'RESET_OPERATIONAL_DATA'})
    assert response.status_code==200,response.text
    assert response.json()['complete'] and not db.list_events() and not db.list_cameras()
    assert not runtime.has_live_threads() and not capture.capture_service.has_live_threads()
    assert all(l.closed for l in setup.landmarks) and all(c.closed for c in setup.opened)


def test_mjpeg_available_for_each_id_websocket_contains_per_camera_state(setup):
    async def read_two():
        for camera_id in (1,setup.second):
            response=await api.stream(camera_id)
            chunk=await anext(response.body_iterator)
            assert b'\xff\xd8\xff' in chunk
            await response.body_iterator.aclose()
    asyncio.run(read_two())
    with setup.client.websocket_connect('/ws/live') as websocket:
        message=websocket.receive_json()
        assert {c['camera_id'] for c in message['monitoring']['cameras']}=={1,setup.second}


def test_all_enabled_cameras_protected_during_global_monitoring(setup):
    setup.client.post('/api/monitor/start')
    for camera_id in (1,setup.second):
        assert setup.client.delete(f'/api/cameras/{camera_id}').status_code==409
        assert setup.client.patch(f'/api/cameras/{camera_id}',json={'enabled':False}).status_code==409
        assert setup.client.patch(f'/api/cameras/{camera_id}',json={'name':'Metadata'}).status_code==200
    assert setup.client.post('/api/cameras',json={'name':'Third','position':3,'source_url':'rtsp://fake.invalid/three'}).status_code==409


def test_actual_pose_exception_closes_own_resources_and_other_camera_runs(setup,monkeypatch):
    engine = __import__('backend.runtime',fromlist=['importlib']).importlib.import_module('ignored')
    make_landmarker = engine.create_landmarker
    def create():
        landmarker = make_landmarker()
        original = landmarker.detect_for_video
        def detect(image,timestamp):
            if int(image.data.mean()) == 180:
                raise RuntimeError('private-rtsp-credential-should-not-leak')
            return original(image,timestamp)
        landmarker.detect_for_video = detect
        return landmarker
    monkeypatch.setattr(engine,'create_landmarker',create)
    setup.client.post('/api/monitor/start')
    until(lambda:runtime.camera_status(setup.second)['status']=='ERROR')
    until(lambda:runtime.camera_status(1)['status']=='RUNNING')
    until(lambda:runtime.get(setup.second)._thread and not runtime.get(setup.second)._thread.is_alive())
    assert any(l.closed for l in setup.landmarks)
    assert 'private' not in str(setup.client.get('/api/monitor/status').json())
    assert setup.client.get(f'/api/cameras/{setup.second}/snapshot.jpg').status_code == 200


def test_sqlite_failure_while_marking_unobserved_does_not_abort_cleanup(setup,monkeypatch):
    setup.client.post('/api/monitor/start');until(lambda:len(db.list_events())==2)
    def fail(*args):raise sqlite3.OperationalError('disk-private-information')
    import sqlite3
    monkeypatch.setattr(db,'get_event',fail)
    response = setup.client.post('/api/monitor/stop')
    assert response.status_code == 200
    assert not runtime.has_live_threads() and all(l.closed for l in setup.landmarks)
    assert all(c['video_available'] for c in setup.client.get('/api/cameras').json())
