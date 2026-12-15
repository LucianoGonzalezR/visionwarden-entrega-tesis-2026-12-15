from types import SimpleNamespace
import pytest
from fastapi.testclient import TestClient
from backend import api,database as db,smtp_settings as smtp,notifications
from backend.camera_credentials import CredentialError


@pytest.fixture
def client(monkeypatch):
    vault={}
    backend=SimpleNamespace(get_password=lambda service,user:vault.get(service),
        set_password=lambda service,user,password:vault.__setitem__(service,password),
        delete_password=lambda service,user:vault.pop(service,None))
    monkeypatch.setattr(smtp,'_backend',lambda:backend)
    monkeypatch.setattr(smtp,'list_references',lambda:{key[len(smtp.SERVICE)+1:] for key in vault})
    from backend import camera_credentials
    monkeypatch.setattr(camera_credentials,'list_references',lambda:set())
    with TestClient(api.app) as client:
        client.vault=vault
        yield client


def config(**changes):
    return dict(host='smtp.example.org',port=587,username='sender@example.org',sender_email='sender@example.org',password='synthetic-app-password',**changes)


def test_password_only_in_vault_and_public_metadata(client):
    response=client.patch('/api/smtp/settings',json=config())
    assert response.status_code==200 and response.json()['configured']
    assert 'password' not in response.json() and 'credential_ref' not in response.json()
    assert list(client.vault.values())==['synthetic-app-password']
    with db.connection() as con:
        for name in ('smtp_settings','smtp_credential_cleanup'):
            assert 'synthetic-app-password' not in str([tuple(r) for r in con.execute(f'SELECT * FROM {name}')])
    assert 'synthetic-app-password' not in str(client.get('/openapi.json').json())


def test_update_conserves_rotates_and_deletes_credentials(client):
    client.patch('/api/smtp/settings',json=config())
    old=smtp.row()['credential_ref']
    payload=config();payload.pop('password');payload['sender_email']='other@example.org'
    assert client.patch('/api/smtp/settings',json=payload).status_code==200
    assert smtp.row()['credential_ref']==old
    payload['username']='new@example.org'
    assert client.patch('/api/smtp/settings',json=payload).status_code==422
    payload['password']='replacement'
    assert client.patch('/api/smtp/settings',json=payload).status_code==200
    assert old!=smtp.row()['credential_ref'] and list(client.vault.values())==['replacement']
    assert client.delete('/api/smtp/settings').json()['mode']=='DISABLED'
    assert not client.vault


def test_windows_failure_does_not_replace_active_config(client,monkeypatch):
    client.patch('/api/smtp/settings',json=config());before=smtp.row()
    real=smtp._backend()
    broken=SimpleNamespace(get_password=real.get_password,delete_password=real.delete_password,
                          set_password=lambda *args:(_ for _ in ()).throw(CredentialError()))
    monkeypatch.setattr(smtp,'_backend',lambda:broken)
    payload=config();payload['password']='new'
    assert client.patch('/api/smtp/settings',json=payload).status_code==503
    assert smtp.row()==before and list(client.vault.values())==['synthetic-app-password']


@pytest.mark.parametrize('field,value',[('host','smtp.example.org/private'),('sender_email','bad\r\nBcc:evil@example.org'),('username','bad\nuser'),('password','secret\nprivate')])
def test_invalid_sender_input_is_sanitized(client,field,value):
    payload=config();payload[field]=value
    response=client.patch('/api/smtp/settings',json=payload)
    assert response.status_code==422 and value not in response.text
    assert not client.vault


def test_send_uses_stored_sender_starttls_and_separate_destination(client,monkeypatch):
    client.patch('/api/smtp/settings',json=config())
    db.update_settings(notification_email='recipient@example.org')
    recorded={}
    class Connection:
        def __init__(self,host,port,timeout):recorded.update(host=host,port=port,timeout=timeout)
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def starttls(self,context):recorded['certificate_verified']=context.check_hostname
        def login(self,user,password):recorded.update(user=user,password=password)
        def send_message(self,message):recorded['message']=message
    monkeypatch.setattr(notifications.smtplib,'SMTP',Connection)
    response=client.post('/api/notifications/test-email')
    assert response.status_code==200 and recorded['certificate_verified']
    assert recorded['message']['To']=='recipient@example.org'
    assert 'sender@example.org' in recorded['message']['From']
    assert recorded['password']=='synthetic-app-password'
    assert 'synthetic-app-password' not in recorded['message'].as_string()


def test_factory_reset_clears_sender_and_vault(client):
    client.patch('/api/smtp/settings',json=config())
    response=client.post('/api/maintenance/reset',json={'confirmation':'RESET_OPERATIONAL_DATA'})
    assert response.status_code==200,response.text
    assert not client.vault and smtp.row()['mode']=='DISABLED'


def test_desktop_does_not_fall_back_to_development_env(client,monkeypatch):
    monkeypatch.setenv('VISIONWARDEN_DESKTOP','1')
    monkeypatch.setenv('VISIONWARDEN_SMTP_PASSWORD','development-secret')
    with pytest.raises(RuntimeError):smtp.sending_config()
    assert not client.get('/api/smtp/settings').json()['configured']


def test_first_run_skip_is_durable_and_reset_reopens_it(client,monkeypatch):
    monkeypatch.setenv('VISIONWARDEN_DESKTOP','1')
    assert client.get('/api/setup/status').json()['required']
    assert client.post('/api/setup/complete',json={}).status_code==422
    assert client.get('/api/setup/status').json()['required']
    assert client.post('/api/setup/complete',json={'skip_email':True}).json()['completed']
    db.init_db()  # Reinitialization/update preserves the completion flag.
    assert not client.get('/api/setup/status').json()['required']
    assert not client.get('/api/smtp/settings').json()['configured']
    assert client.post('/api/maintenance/reset',json={'confirmation':'RESET_OPERATIONAL_DATA'}).json()['complete']
    assert client.get('/api/setup/status').json()['required']


def test_upgrade_requests_google_once_without_losing_previous_sender_on_failure(client,monkeypatch):
    monkeypatch.setenv('VISIONWARDEN_DESKTOP','1')
    client.patch('/api/smtp/settings',json=config())
    before=smtp.row()
    db.init_db()
    assert client.get('/api/setup/status').json()['required']
    assert client.get('/api/setup/status').json()['reason']=='SMTP_UPGRADE_REQUIRED'
    assert client.post('/api/setup/complete',json={}).status_code==422
    assert smtp.row()==before
    assert list(client.vault.values())==['synthetic-app-password']
    assert client.post('/api/setup/complete',json={'skip_email':True}).status_code==200
    assert not client.get('/api/setup/status').json()['required']
    assert smtp.row()['mode']=='DISABLED' and not client.vault


def test_setup_requires_session_and_does_not_affect_browser_startup(client):
    assert not client.get('/api/setup/status').json()['required']
    client.headers.pop('X-VisionWarden-Session');client.cookies.clear()
    assert client.get('/api/setup/status').status_code==401
    assert client.post('/api/setup/complete',json={'skip_email':True}).status_code==401
