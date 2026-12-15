"""API/migration/reset checks with synthetic tokens, never a real Google account."""
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend import api,database as db,gmail_oauth as gmail,mail_sender,smtp_settings as smtp
from backend import camera_credentials


@pytest.fixture
def client(monkeypatch):
    vault={}
    backend=SimpleNamespace(get_password=lambda target,user:vault.get(target),
        set_password=lambda target,user,value:vault.__setitem__(target,value),
        delete_password=lambda target,user:vault.pop(target,None))
    monkeypatch.setattr(gmail,'_backend',lambda:backend)
    monkeypatch.setattr(smtp,'_backend',lambda:backend)
    monkeypatch.setattr(camera_credentials,'list_references',lambda:set())
    monkeypatch.setattr(gmail,'list_references',lambda:{target[len(gmail.SERVICE)+1:] for target in vault if target.startswith(gmail.SERVICE+'/')})
    monkeypatch.setattr(smtp,'list_references',lambda:{target[len(smtp.SERVICE)+1:] for target in vault if target.startswith(smtp.SERVICE+'/')})
    monkeypatch.setattr(gmail,'_on_connected',mail_sender.on_google_connected)
    with TestClient(api.app) as client:
        client.vault=vault
        yield client


def save_google(monkeypatch):
    current=dict(id='d'*32,status='EXCHANGING',error_code=None,cancel=threading.Event(),deadline=time.monotonic()+180)
    monkeypatch.setattr(gmail,'_job',current)
    credentials=SimpleNamespace(refresh_token='synthetic-google-refresh',token='synthetic-access',
        valid=True,scopes=list(gmail.SCOPES),granted_scopes=list(gmail.SCOPES))
    gmail._store_account(current,credentials,'sender@example.org','synthetic-subject')


def test_schema_contains_metadata_only_and_google_apis_require_session(client):
    with db.connection() as con:
        fields={row['name'] for row in con.execute('PRAGMA table_info(gmail_oauth_settings)')}
    assert fields=={'id','email','google_sub','credential_ref','status','connected_at','updated_at','last_error_code'}
    assert not {'refresh_token','access_token','authorization_code','password'}&fields
    client.headers.pop('X-VisionWarden-Session');client.cookies.clear()
    for path in ('/api/mail/sender','/api/mail/google/status'):
        assert client.get(path).status_code==401
    for path in ('/api/mail/google/connect','/api/mail/google/cancel'):
        assert client.post(path).status_code==401
    assert client.delete('/api/mail/google').status_code==401


def test_one_time_setup_requires_google_confirmation_and_preserves_recipient(client,monkeypatch):
    monkeypatch.setenv('VISIONWARDEN_DESKTOP','1')
    db.update_settings(notification_email='recipient@example.net')
    assert client.get('/api/setup/status').json()['required']
    assert client.post('/api/setup/complete',json={}).status_code==422
    save_google(monkeypatch)
    state=client.get('/api/mail/sender').json()
    assert state['provider']=='GMAIL_OAUTH2' and state['configured'] and state['email']=='sender@example.org'
    assert client.post('/api/setup/complete',json={}).json()['completed']
    db.init_db()
    assert not client.get('/api/setup/status').json()['required']
    assert db.get_settings()['notification_email']=='recipient@example.net'
    with db.connection() as con:
        con.execute("UPDATE gmail_oauth_settings SET status='RECONNECT_REQUIRED' WHERE id=1")
    assert client.get('/api/setup/status').json()['reason']=='RECONNECT_REQUIRED'


def test_successful_google_connection_retires_smtp_without_discarding_recipient(client,monkeypatch):
    client.patch('/api/smtp/settings',json=dict(host='smtp.example.org',port=587,
        username='old@example.org',sender_email='old@example.org',password='synthetic-smtp-password'))
    db.update_settings(notification_email='recipient@example.net')
    assert client.get('/api/mail/sender').json()['provider']=='SMTP'
    save_google(monkeypatch)
    assert smtp.row()['mode']=='DISABLED'
    assert list(client.vault.values())==['synthetic-google-refresh']
    assert db.get_settings()['notification_email']=='recipient@example.net'
    assert 'synthetic-google-refresh' not in json.dumps(client.get('/api/mail/sender').json())


def test_skip_disables_google_locally_without_remote_revoke_and_preserves_destination(client,monkeypatch):
    monkeypatch.setenv('VISIONWARDEN_DESKTOP','1')
    save_google(monkeypatch)
    mail_sender.request_setup()
    monkeypatch.setattr(gmail,'_revoke',lambda *args:pytest.fail('Skipping setup does not contact Google'))
    db.update_settings(notification_email='recipient@example.net')
    assert client.post('/api/setup/complete',json={'skip_email':True}).status_code==200
    assert not client.vault
    assert gmail.row()['status']=='NOT_CONFIGURED'
    assert db.get_settings()['notification_email']=='recipient@example.net'
    assert not client.get('/api/setup/status').json()['required']


def test_reset_removes_google_metadata_token_and_setup_without_remote_calls(client,monkeypatch):
    monkeypatch.setenv('VISIONWARDEN_DESKTOP','1')
    save_google(monkeypatch)
    client.post('/api/setup/complete',json={})
    mail_sender.request_setup()
    assert client.get('/api/setup/status').json()['reason']=='MAIL_SETUP_REQUESTED'
    monkeypatch.setattr(gmail,'_revoke',lambda *args:pytest.fail('Factory reset is local'))
    response=client.post('/api/maintenance/reset',json={'confirmation':'RESET_OPERATIONAL_DATA'})
    assert response.status_code==200 and response.json()['complete']
    assert not client.vault and gmail.row()['status']=='NOT_CONFIGURED'
    assert gmail.row()['email']=='' and gmail.row()['credential_ref'] is None
    with db.connection() as con:
        assert not con.execute('SELECT * FROM gmail_credential_cleanup').fetchall()
        assert con.execute('SELECT value FROM operational_state WHERE key=?',(mail_sender.SETUP_KEY,)).fetchone() is None
    assert client.get('/api/setup/status').json()['reason']=='INITIAL_SETUP'


def test_connect_error_is_sanitized_and_cancellation_only_affects_authorization(client,monkeypatch):
    monkeypatch.setattr(gmail,'start_authorization',lambda:(_ for _ in ()).throw(gmail.GmailError('CLIENT_NOT_CONFIGURED')))
    result=client.post('/api/mail/google/connect')
    assert result.status_code==409 and result.json()['detail']['error_code']=='CLIENT_NOT_CONFIGURED'
    save_google(monkeypatch)
    previous=gmail.row()
    assert client.post('/api/mail/google/cancel').status_code==200
    assert gmail.row()==previous and list(client.vault.values())==['synthetic-google-refresh']


def test_request_and_clear_setup_do_not_read_storage_or_call_providers(monkeypatch):
    def forbidden(*args,**kwargs):
        pytest.fail('A setup request must not read user data or contact providers')
    monkeypatch.setattr(db,'connection',forbidden)
    monkeypatch.setattr(gmail,'public',forbidden)
    monkeypatch.setattr(smtp,'public',forbidden)
    monkeypatch.setattr(gmail,'start_authorization',forbidden)
    monkeypatch.setattr(gmail,'cancel_authorization',forbidden)
    monkeypatch.setattr(gmail,'send_message',forbidden)
    mail_sender.request_setup()
    mail_sender.request_setup()
    mail_sender.clear_setup_request()
    mail_sender.clear_setup_request()


def test_reopening_completed_setup_and_cancelling_preserve_all_operational_data(client,monkeypatch):
    monkeypatch.setenv('VISIONWARDEN_DESKTOP','1')
    save_google(monkeypatch)
    db.update_settings(notification_email='recipient@example.net')
    cameras=db.list_cameras()
    camera=cameras[0] if cameras else db.create_camera(name='Synthetic camera',
        location='Synthetic zone',source_url='synthetic-source',enabled=False,position=1)
    db.start_event(camera['id'],confidence=.82)
    assert not client.post('/api/setup/complete',json={}).json()['required']
    def snapshot():
        with db.connection() as con:
            names=[row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
            return {name:[tuple(row) for row in con.execute('SELECT * FROM '+name+' ORDER BY rowid')] for name in names}
    previous=snapshot();credentials=dict(client.vault)
    monkeypatch.setattr(gmail,'start_authorization',lambda:pytest.fail('Reopening cannot open Google'))
    mail_sender.request_setup()
    status=client.get('/api/setup/status').json()
    assert status['required'] and status['completed'] and status['reason']=='MAIL_SETUP_REQUESTED'
    assert snapshot()==previous and client.vault==credentials
    assert client.post('/api/mail/google/cancel').status_code==200
    assert client.get('/api/setup/status').json()['reason']=='MAIL_SETUP_REQUESTED'
    assert snapshot()==previous and client.vault==credentials
    assert not client.post('/api/setup/complete',json={}).json()['required']
    assert snapshot()==previous and client.vault==credentials
    mail_sender.request_setup()
    mail_sender.clear_setup_request()
    assert not client.get('/api/setup/status').json()['required']
    assert snapshot()==previous and client.vault==credentials


def test_unconfirmed_google_setup_keeps_manual_request_and_smtp_sender(client,monkeypatch):
    monkeypatch.setenv('VISIONWARDEN_DESKTOP','1')
    client.patch('/api/smtp/settings',json=dict(host='smtp.example.org',port=587,
        username='previous@example.org',sender_email='previous@example.org',password='synthetic-smtp-password'))
    db.update_settings(notification_email='recipient@example.net')
    previous=smtp.row();credentials=dict(client.vault)
    mail_sender.request_setup()
    assert client.post('/api/setup/complete',json={}).status_code==422
    assert client.get('/api/setup/status').json()['reason']=='MAIL_SETUP_REQUESTED'
    assert client.post('/api/mail/google/cancel').status_code==200
    assert client.get('/api/setup/status').json()['reason']=='MAIL_SETUP_REQUESTED'
    assert smtp.row()==previous and client.vault==credentials
    assert db.get_settings()['notification_email']=='recipient@example.net'


def test_manual_setup_request_only_requires_desktop_setup(client,monkeypatch):
    save_google(monkeypatch)
    client.post('/api/setup/complete',json={})
    mail_sender.request_setup()
    monkeypatch.setenv('VISIONWARDEN_DESKTOP','0')
    status=client.get('/api/setup/status').json()
    assert not status['desktop'] and not status['required'] and status['reason'] is None
    monkeypatch.setenv('VISIONWARDEN_DESKTOP','1')
    assert client.get('/api/setup/status').json()['reason']=='MAIL_SETUP_REQUESTED'


def test_manual_setup_request_survives_failed_completion_transaction(client,monkeypatch):
    monkeypatch.setenv('VISIONWARDEN_DESKTOP','1')
    save_google(monkeypatch)
    client.post('/api/setup/complete',json={})
    mail_sender.request_setup()
    original=db.connection
    @contextmanager
    def fail_commit():
        with original() as con:
            yield con
            if con.total_changes:
                raise sqlite3.OperationalError('Synthetic completion commit failed')
    with monkeypatch.context() as scoped:
        scoped.setattr(db,'connection',fail_commit)
        with pytest.raises(sqlite3.OperationalError,match='Synthetic completion'):
            mail_sender.complete_setup(SimpleNamespace(skip_email=False))
    assert client.get('/api/setup/status').json()['reason']=='MAIL_SETUP_REQUESTED'
    assert gmail.row()['status']=='CONNECTED'
    assert list(client.vault.values())==['synthetic-google-refresh']


def test_windows_credential_read_failure_is_visible_without_reauth_or_delivery(client,monkeypatch):
    save_google(monkeypatch)
    db.update_settings(notification_email='recipient@example.net')
    gmail.clear_cache()
    reference=gmail.row()['credential_ref']
    def unavailable(*args):
        raise camera_credentials.CredentialError()
    monkeypatch.setattr(gmail,'get_secret',unavailable)
    monkeypatch.setattr(gmail,'_session',lambda *args:pytest.fail('No delivery with an unreadable Windows token'))
    monkeypatch.setattr(gmail,'_bounded_request',lambda:pytest.fail('No Google refresh after a Windows read failure'))
    response=client.post('/api/notifications/test-email')
    assert response.status_code==503
    state=client.get('/api/mail/google/status').json()
    assert state['status']=='CONNECTED' and state['last_error_code']=='TOKEN_UNAVAILABLE'
    assert gmail.row()['credential_ref']==reference
    assert 'synthetic-google-refresh' not in json.dumps(state)
