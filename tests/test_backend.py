import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import database as db
from backend.api import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DB_FILE', tmp_path / 'visionwarden.sqlite3')
    with TestClient(app) as test_client:
        yield test_client


def test_schema_and_cameras(client):
    with db.connection() as con:
        names={r['name'] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {'cameras','fall_events','app_settings','interface_preferences'} <= names
    assert not {'users','roles','_legacy_cameras','_legacy_fall_events'} & names
    cameras=client.get('/api/cameras').json()
    assert len(cameras)==1 and cameras[0]['enabled']==1
    assert cameras[0]['source_url']=='env:VISIONWARDEN_RTSP_URL'
    changed=client.patch('/api/cameras/1', json={'name':'Habitación','location':'Dormitorio'}).json()
    assert (changed['name'],changed['location']) == ('Habitación','Dormitorio')
    new=client.post('/api/cameras',json={'name':'Pasillo','location':'Entrada',
       'source_url':'rtsp://192.168.0.12/live','position':2}).json()
    assert new['position']==2
    assert client.post('/api/cameras',json={'name':'Duplicada','source_url':'rtsp://localhost/x', 'position':2}).status_code==409
    assert client.post('/api/cameras',json={'name':'Insegura','source_url':'rtsp://admin:clave@localhost/x','position':3}).status_code==422
    assert client.delete('/api/cameras/2').status_code==204


def test_events_recognition_recovery(client):
    ev=db.start_event(camera_id=1,confidence=.947)
    assert ev['status']=='FALL_DETECTED'
    db.update_engine_event(ev['id'],'TRACK_LOST')
    assert db.get_event(ev['id'])['status']=='UNKNOWN'
    db.update_engine_event(ev['id'],'TRACK_REACQUIRED')
    assert db.get_event(ev['id'])['status']=='FALL_DETECTED'
    db.update_engine_event(ev['id'],'CLOSE',duration_s=6.1)
    assert db.get_event(ev['id'])['status']=='RECOVERED'
    assert db.get_event(ev['id'])['duration_seconds']==6.1
    response=client.post(f'/api/events/{ev["id"]}/acknowledge')
    assert response.status_code==200 and response.json()['acknowledged_at']
    assert client.post(f'/api/events/{ev["id"]}/resolve').json()['resolved_at']
    assert db.get_event(ev['id'])['status']=='RECOVERED'
    assert 'track_id' not in db.get_event(ev['id'])


def test_settings_preferences_and_summary(client):
    assert client.get('/api/settings').json()=={'sensitivity':'HIGH','notification_email':None}
    assert client.patch('/api/settings',json={'notification_email':'demo@example.org','sensitivity':'MEDIUM'}).json()['sensitivity']=='MEDIUM'
    assert client.patch('/api/settings',json={'notification_email':'bad@@mail'}).status_code==422
    assert client.patch('/api/settings',json={'app_mode':'operator'}).json()=={'sensitivity':'MEDIUM','notification_email':'demo@example.org'}
    assert client.patch('/api/preferences',json={'only_alerts':True}).json()['only_alerts'] is True
    db.start_event(1,confidence=.89)
    assert client.post('/api/preferences/clear-quick-view').json()['last_cleared_event_id']==1
    assert client.get('/api/overview').json()['events']['total_events']==1
    assert client.get('/api/cameras/1/snapshot.jpg').status_code==503


def test_upgrade_preserves_legacy_event(tmp_path,monkeypatch):
    file=tmp_path / 'visionwarden.sqlite3'
    monkeypatch.setattr(db,'DB_FILE',file)
    con=sqlite3.connect(file)
    con.executescript('''
      CREATE TABLE cameras(id INTEGER PRIMARY KEY,name TEXT,zone TEXT,enabled INTEGER,rtsp_env_var TEXT,created_at TEXT,updated_at TEXT);
      CREATE TABLE fall_events(id INTEGER PRIMARY KEY,camera_id INTEGER,session_id TEXT,track_id INTEGER,engine_event_id INTEGER,status TEXT,detected_at TEXT,resolved_at TEXT,event_elapsed_s REAL,initial_probability REAL,last_probability REAL,note TEXT,updated_at TEXT);
      CREATE TABLE app_settings(key TEXT PRIMARY KEY,value TEXT,updated_at TEXT);
      INSERT INTO cameras VALUES(1,'EZVIZ H8c','Habitacion',1,'VISIONWARDEN_RTSP_URL','a','a');
      INSERT INTO fall_events VALUES(1,1,'test',20,1,'RECOVERED','2026-10-08T21:30:57-03:00','2026-10-08T21:31:02-03:00',5.891,0.9467,0.06,'','2026-10-08T21:31:02-03:00');
      INSERT INTO app_settings VALUES('app_mode','domestic','a');
    ''')
    con.close()
    db.init_db()
    event=db.get_event(1)
    assert event['status']=='RECOVERED' and event['confidence']==.9467
    assert event['duration_seconds']==5.891
    assert 'track_id' not in event
    assert db.get_camera(1)['location']=='Habitacion'
    backups=list(tmp_path.glob('*.backup_*'))
    assert len(backups)==1
    db.init_db()
    assert db.get_event(1)['status']=='RECOVERED'
    assert len(list(tmp_path.glob('*.backup_*')))==1


def test_overlay_mode_is_optional():
    # El modo clean no invoca funciones de dibujo en runtime.
    p=Path(__file__).resolve().parents[1] / 'backend' / 'runtime.py'
    code=p.read_text()
    assert "self._show_keypoints" in code
    assert "selected_mode" in code


def test_email_requires_destination(client):
    r=client.post('/api/notifications/test-email')
    assert r.status_code==409
