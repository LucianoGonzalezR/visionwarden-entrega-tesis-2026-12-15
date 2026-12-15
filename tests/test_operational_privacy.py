"""All destructive checks operate on temporary databases/files and mocked vaults."""
import ast
import csv
from collections import deque
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend import api, capture, database as db, notifications, camera_credentials as credentials
from backend import operational_logs as logs
from backend.operation_gate import gate, OperationGate
from backend.runtime_logging import RuntimeEventLogger, RuntimePerformanceMonitor, safe_row

REF = 'camera/' + 'a'*32 + '/' + 'b'*32
OTHER_REF = 'camera/' + 'c'*32 + '/' + 'd'*32


@pytest.fixture
def client(tmp_path, monkeypatch):
    capture.capture_service.stop()
    monkeypatch.setattr(db, 'DB_FILE', tmp_path/'app.sqlite3')
    vault = {}
    monkeypatch.setattr(credentials, 'list_references', lambda: set(vault))
    monkeypatch.setattr(credentials, 'get_password', lambda ref: vault.get(ref))
    monkeypatch.setattr(credentials, 'delete_password', lambda ref: vault.pop(ref, None))
    monkeypatch.setattr(credentials, 'set_password', lambda ref, value: vault.__setitem__(ref, value))
    with TestClient(api.app) as client:
        client.vault = vault
        yield client
    gate.reopen()


@pytest.fixture
def engine():
    # Load the exact production formatting/metrics classes without initializing
    # MediaPipe, models or the experimental logger constructor.
    source = Path('main_fallguard_v2_multipersona_visual.py').read_text(encoding='utf-8')
    tree = ast.parse(source)
    nodes = [node for node in tree.body if isinstance(node, ast.ClassDef) and
             node.name in {'RealtimeLogger', 'PerformanceMonitor'}]
    namespace = dict(datetime=datetime, np=np, time=time, deque=deque)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), '<production log adapters>', 'exec'), namespace)
    return SimpleNamespace(**{name:namespace[name] for name in ('RealtimeLogger','PerformanceMonitor')})


def track():
    return SimpleNamespace(track_id=8, visible=True, missing_frames=0, prob_fall=.8,
        raw_fall=True, last_pose={'torso_angle_deg':35,'bbox_width':.2,'bbox_height':.5},
        pose_quality={'accepted':True,'reason':'OK'},
        window_meta={'status':'OK','n_frames':20,'n_valid':20,'valid_ratio':1})


@pytest.mark.parametrize('mode', ['normal','diagnostic'])
def test_functional_events_independent_from_csv(client, monkeypatch, engine, mode):
    monkeypatch.setenv('VISIONWARDEN_LOG_MODE', mode)
    sent = []
    monkeypatch.setattr(notifications, 'notify_event_async', sent.append)
    ids = {}
    logger = RuntimeEventLogger(engine, 1, ids)
    person = track()
    logger.log_event(action='OPEN', track=person, event_id=11, prob_fall=.8, torso_angle=35, event_elapsed=0)
    logger.log_inference(elapsed_ms=1500, detected_people=1, track=person, threshold=.43,
                         event_state={'active':True,'event_id':11,'elapsed':1.5})
    monitor = RuntimePerformanceMonitor(engine, logger)
    metrics = monitor.update(capture=SimpleNamespace(stats=lambda:('CONNECTED',15,0)),
        seq=1, captured_at=time.monotonic(), pose_ms=30, tracking_ms=40, process_ms=70,
        width=960, height=540, people=1)
    assert metrics['people']==1
    sqlite_id=ids[(8,11)]
    logger.log_event(action='TRACK_LOST',track=person,event_id=11,prob_fall=.8,torso_angle=35,event_elapsed=2)
    assert db.get_event(sqlite_id)['status']=='UNKNOWN'
    logger.log_event(action='TRACK_REACQUIRED',track=person,event_id=11,prob_fall=.8,torso_angle=35,event_elapsed=3)
    assert db.get_event(sqlite_id)['status']=='FALL_DETECTED'
    logger.log_event(action='CLOSE',track=person,event_id=11,prob_fall=.1,torso_angle=80,event_elapsed=4)
    assert db.get_event(sqlite_id)['status']=='RECOVERED'
    assert db.get_event(sqlite_id)['duration_seconds']==4
    assert len(sent)==1 and sent[0]['camera_id']==1
    assert len(logger.session_id)==32
    monitor.close(); logger.close()
    files=list(logs.get_store().root.glob('*.csv'))
    if mode=='normal':
        assert not files
    else:
        assert len(files)==3
        for path in files:
            with path.open(newline='',encoding='utf-8') as f:
                rows=list(csv.DictReader(f))
            assert rows[0]['camera_id']=='1' and rows[0]['session_id']==logger.session_id
            if path.name.startswith(('events_','inferences_')):
                assert rows[0]['sqlite_event_id']==str(sqlite_id)


def test_diagnostic_io_failure_does_not_disable_history(client, monkeypatch, engine):
    monkeypatch.setenv('VISIONWARDEN_LOG_MODE','diagnostic')
    sent=[]
    monkeypatch.setattr(notifications,'notify_event_async',sent.append)
    logger=RuntimeEventLogger(engine,1,{})
    def failed(*args): raise OSError('synthetic-sensitive-error')
    monkeypatch.setattr(logger.event_writer.writer,'writerow',failed)
    logger.log_event(action='OPEN',track=track(),event_id=1,prob_fall=.8,torso_angle=35,event_elapsed=0)
    assert len(db.list_events())==1 and len(sent)==1
    logger.close()


def test_sanitized_messages_and_diagnostic_cells(client):
    secret='rtsp://user:secret@camera.invalid/live recipient@example.org token-value'
    assert secret not in json.dumps(safe_row({'pose_quality_reason':secret,'prob_fall':secret}))
    logs.technical('runtime_error')
    for path in logs.get_store().root.glob('*.log'):
        assert secret not in path.read_text()
        assert 'track_id' not in path.read_text()
    record=logging.LogRecord('uvicorn.access',logging.INFO,'',0,secret,(),None)
    logs.SafeServerFilter().filter(record)
    assert secret not in record.getMessage()


@pytest.mark.parametrize('status', [200, 404, 503])
def test_safe_access_filter_compatible_with_actual_uvicorn_formatter(status):
    from uvicorn.logging import AccessFormatter
    secret = '/camera?password=synthetic-secret&email=recipient@example.org'
    record = logging.LogRecord('uvicorn.access', logging.INFO, '', 0,
        '%s - "%s %s HTTP/%s" %s', ('private-address', 'GET', secret, '1.1', status), None)
    logs.SafeServerFilter().filter(record)
    formatter = AccessFormatter('%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False)
    message = formatter.format(record)
    assert str(status) in message and 'REQUEST / HTTP/1.1' in message
    assert 'synthetic-secret' not in message and 'recipient@example.org' not in message
    assert 'private-address' not in message


def test_rotation_age_global_limit_active_and_foreign_files(tmp_path):
    clock=[time.time()]
    store=logs.LogStore(tmp_path/'logs',segment_bytes=256,total_bytes=1024,clock=lambda:clock[0])
    store.root.mkdir()
    foreign=store.root/'research.csv'; foreign.write_text('evidence')
    writer=store.writer('technical','a'*32)
    for _ in range(12): writer.write('x'*100+'\n')
    assert len(store.owned_files())>=2
    assert sum(p.stat().st_size for p in store.owned_files())<=1024
    active=writer.path
    os.utime(active,(clock[0]-8*86400,clock[0]-8*86400))
    store.cleanup()
    assert active.exists()  # Never delete an open file.
    writer.close(); store.cleanup()
    assert not active.exists() and foreign.read_text()=='evidence'
    store.close()


def test_housekeeping_closes_expired_segment_before_removal(tmp_path):
    now=[time.time()]
    store=logs.LogStore(tmp_path/'logs',segment_bytes=256,total_bytes=1024,clock=lambda:now[0])
    writer=store.writer('technical','a'*32); writer.write('record\n')
    path=writer.path
    now[0]+=8*86400
    store.maintain()
    assert writer.file is None and not path.exists()
    writer.write('new record\n')
    assert writer.path!=path and writer.path.exists()
    store.close()


def seed(client):
    client.vault[REF]='synthetic-password'
    client.vault[OTHER_REF]='synthetic-orphan'
    with db.connection() as con:
        con.execute('UPDATE cameras SET credential_ref=? WHERE id=1',(REF,))
    db.start_event(1,.8)
    db.update_settings(notification_email='synthetic@example.org',sensitivity='MEDIUM')
    db.update_preferences(only_alerts=True,show_keypoints=False,last_cleared_event_id=3)
    backup=db.DB_FILE.with_name(db.DB_FILE.name+'.backup_20261012_120000')
    backup.write_bytes(b'synthetic-old-backup')
    diagnostic=logs.get_store().writer('events','f'*32,['test'])
    diagnostic.writerow({'test':'synthetic-data'}); diagnostic.close()
    foreign=logs.get_store().root/'research.csv'; foreign.write_text('preserve')
    research=db.DB_FILE.parent/'logs_fallguard_realtime'
    research.mkdir(); (research/'evidence.csv').write_text('preserve')
    return backup,foreign,research


def request_reset(client):
    return client.post('/api/maintenance/reset',json={'confirmation':'RESET_OPERATIONAL_DATA'})


def test_reset_confirmation_cancel_and_local_restriction(client):
    seed(client)
    for body in ({},{'confirmation':'CANCEL'},{'confirmation':False}):
        assert client.post('/api/maintenance/reset',json=body).status_code==422
    assert client.post('/api/maintenance/reset',json={'confirmation':'RESET_OPERATIONAL_DATA'},
                       headers={'Origin':'https://external.invalid'}).status_code==403
    assert len(db.list_cameras())==1 and len(db.list_events())==1 and client.vault


def test_complete_reset_idempotent_restart_and_reconfigure(client):
    backup,foreign,research=seed(client)
    response=request_reset(client)
    assert response.status_code==200, response.text
    assert response.json()['complete'] and not response.json()['retry_required']
    assert not db.list_cameras() and not db.list_events() and not client.vault
    assert db.get_settings()=={'sensitivity':'HIGH','notification_email':None}
    assert db.get_preferences()=={'only_alerts':False,'last_cleared_event_id':0,'show_keypoints':True}
    assert not backup.exists() and not logs.get_store().owned_files()
    assert foreign.read_text()=='preserve' and (research/'evidence.csv').read_text()=='preserve'
    assert client.get('/api/monitor/status').json()['camera_id'] is None
    assert request_reset(client).status_code==200
    db.init_db()  # Restart must not re-import Legacy from .env.
    assert not db.list_cameras()
    created=client.post('/api/cameras',json={'name':'New','position':1,'enabled':False,
                                         'source_url':'rtsp://fake.invalid/live'})
    assert created.status_code==201
    assert created.json()['id']==1  # Full explicit reset also restores ID counters.
    assert db.DB_FILE.exists() and not db.reset_pending()


def test_partial_credential_failure_durable_retry(client,monkeypatch):
    seed(client)
    delete=credentials.delete_password
    def fail(ref): raise credentials.CredentialError()
    monkeypatch.setattr(credentials,'delete_password',fail)
    response=request_reset(client)
    assert response.status_code==503 and not response.json()['complete']
    assert not response.json()['categories']['credentials']['ok']
    assert db.reset_pending() and not db.list_cameras()
    assert client.get('/api/cameras').status_code==503
    assert 'synthetic-password' not in response.text and REF not in response.text
    with db.connection() as con:
        assert con.execute('SELECT COUNT(*) FROM credential_cleanup').fetchone()[0]==2
    monkeypatch.setattr(credentials,'delete_password',delete)
    assert request_reset(client).json()['complete'] and not client.vault


def test_partial_file_failure_retains_for_retry(client,monkeypatch):
    backup,_,_=seed(client)
    original=Path.unlink
    def fail(path,*args,**kwargs):
        if path==backup: raise PermissionError('synthetic-secret')
        return original(path,*args,**kwargs)
    monkeypatch.setattr(Path,'unlink',fail)
    response=request_reset(client)
    assert response.status_code==503 and not response.json()['categories']['backups']['ok']
    assert backup.exists() and db.reset_pending()
    assert 'synthetic-secret' not in response.text
    monkeypatch.setattr(Path,'unlink',original)
    assert request_reset(client).json()['complete'] and not backup.exists()


def test_reset_rejects_symlink_and_preserves_outside_file(client,tmp_path,monkeypatch):
    outside=tmp_path/'outside.txt'; outside.write_text('do not delete')
    destination=logs.get_store().root/f'events_{"a"*32}_000000.csv'
    try: destination.symlink_to(outside)
    except OSError: pytest.skip('Symlinks unavailable on this Windows configuration')
    response=request_reset(client)
    assert response.status_code==503 and not response.json()['categories']['paths']['ok']
    assert outside.read_text()=='do not delete' and db.list_cameras()
    destination.unlink()


def test_gate_waits_for_inflight_work_and_refuses_new_admissions():
    barrier=OperationGate(); assert barrier.enter()
    barrier.block(); assert not barrier.enter()
    assert not barrier.wait(.01)
    barrier.leave(); assert barrier.wait(.01)
    barrier.reopen(); assert barrier.enter(); barrier.leave()


def test_reset_path_preflight_rejects_link_simulation_before_deletion(client,monkeypatch):
    seed(client)
    root=logs.get_store().root
    original=Path.is_symlink
    monkeypatch.setattr(Path,'is_symlink',lambda path: path==root or original(path))
    response=request_reset(client)
    assert response.status_code==503
    assert response.json()['categories']['paths']['error_code']=='UNSAFE_OPERATIONAL_PATH'
    assert len(db.list_events())==1 and len(db.list_cameras())==1 and client.vault


def test_reset_resource_failure_prevents_any_deletion(client,monkeypatch):
    seed(client)
    monkeypatch.setattr(notifications,'wait_for_notifications',lambda:False)
    response=request_reset(client)
    assert response.status_code==503
    assert response.json()['categories']['resources']['error_code']=='RESOURCES_BUSY'
    assert len(db.list_events())==1 and len(db.list_cameras())==1 and client.vault


def test_pending_reset_startup_blocks_capture_without_importing_legacy(tmp_path,monkeypatch):
    monkeypatch.setattr(db,'DB_FILE',tmp_path/'pending.sqlite3')
    db.init_db()
    with db.connection() as con:
        con.execute('DELETE FROM cameras')
        con.execute("INSERT INTO operational_state VALUES ('reset_pending','1')")
    monkeypatch.setenv('FALLGUARD_RTSP_URL','rtsp://synthetic.invalid/live')
    called=[]
    monkeypatch.setattr(capture,'open_rtsp',lambda value:called.append(value))
    with TestClient(api.app) as client:
        assert client.get('/api/cameras').status_code==503
        assert not db.list_cameras() and not called
    gate.reopen()


def test_reset_handles_enumeration_failure_without_claiming_success(client,monkeypatch):
    def fail():raise credentials.CredentialError()
    monkeypatch.setattr(credentials,'list_references',fail)
    response=request_reset(client)
    assert response.status_code==503 and not response.json()['complete']
    assert not response.json()['categories']['credentials']['ok']
    assert db.reset_pending()


def test_validated_model_bundle_unchanged():
    import joblib
    bundle=joblib.load('modelos_fallguard/rf_v2_20261006_115336/modelo_random_forest_v2.joblib')
    assert bundle['threshold']==.43 and len(bundle['feature_columns'])==170
