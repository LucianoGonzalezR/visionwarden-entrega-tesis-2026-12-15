"""Synthetic OAuth security/storage checks. Never uses real Google/Vault/browser."""
import base64
from email.message import EmailMessage
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlencode,urlsplit,parse_qs

import pytest

from backend import database as db
from backend import gmail_oauth as gmail
from backend.camera_credentials import CredentialError
from backend.operation_gate import gate


@pytest.fixture
def configured(tmp_path,monkeypatch):
    db.init_db()
    with db.connection() as con:
        con.execute("CREATE TABLE IF NOT EXISTS gmail_oauth_settings (id INTEGER PRIMARY KEY,email TEXT,google_sub TEXT,credential_ref TEXT,status TEXT NOT NULL,connected_at TEXT,updated_at TEXT,last_error_code TEXT)")
        con.execute('CREATE TABLE IF NOT EXISTS gmail_credential_cleanup (reference TEXT PRIMARY KEY)')
        con.execute("INSERT OR IGNORE INTO gmail_oauth_settings(id,status) VALUES (1,'NOT_CONFIGURED')")
    client=tmp_path/'google-desktop-client.json'
    client.write_text(json.dumps({'installed':{'client_id':'12345-synthetic.apps.googleusercontent.com',
        'client_secret':'synthetic-public-client-identifier'}}),encoding='utf-8')
    monkeypatch.setattr(gmail,'CLIENT_FILE',client)
    vault={};operations=[]
    class Vault:
        def get_password(self,target,user):operations.append(('get',target));return vault.get(target)
        def set_password(self,target,user,value):operations.append(('set',target));vault[target]=value
        def delete_password(self,target,user):operations.append(('delete',target));vault.pop(target,None)
    backend=Vault()
    monkeypatch.setattr(gmail,'_backend',lambda:backend)
    monkeypatch.setattr(gmail,'list_references',lambda:set())
    monkeypatch.setattr(gmail,'_job',None)
    monkeypatch.setattr(gmail,'_cache',{})
    monkeypatch.setattr(gmail,'_on_connected',None)
    monkeypatch.setattr(gate,'blocked',False)
    return SimpleNamespace(vault=vault,operations=operations,backend=backend,client=client)


def job():
    return dict(id='a'*32,status='EXCHANGING',error_code=None,cancel=threading.Event(),deadline=time.monotonic()+180)


def credentials(refresh='synthetic-refresh-token'):
    return SimpleNamespace(refresh_token=refresh,token='synthetic-access-token',
        scopes=list(gmail.SCOPES),granted_scopes=list(gmail.SCOPES),valid=True)


def connect(monkeypatch,refresh='synthetic-refresh-token'):
    current=job();monkeypatch.setattr(gmail,'_job',current)
    creds=credentials(refresh)
    gmail._store_account(current,creds,'sender@example.org','synthetic-google-sub')
    return creds


def message():
    value=EmailMessage();value['From']='VisionWarden Alertas <sender@example.org>'
    value['To']='recipient@example.net';value['Subject']='Synthetic alert'
    value.set_content('Synthetic event, no personal data.')
    return value


def test_refresh_token_only_in_windows_vault_and_public_has_no_secrets(configured,monkeypatch):
    creds=connect(monkeypatch)
    assert list(configured.vault.values())==[creds.refresh_token]
    assert all(target.startswith(gmail.SERVICE+'/gmail/') for target in configured.vault)
    with db.connection() as con:
        values=str([tuple(row) for row in con.execute('SELECT * FROM gmail_oauth_settings')])
        assert creds.refresh_token not in values and creds.token not in values
        assert con.execute('SELECT COUNT(*) FROM gmail_credential_cleanup').fetchone()[0]==0
    visible=json.dumps(gmail.public())
    assert creds.refresh_token not in visible and creds.token not in visible and 'credential_ref' not in visible
    assert gmail.public()['status']=='CONNECTED' and gmail.sender_email()=='sender@example.org'
    assert gmail.connected()


def test_failed_windows_write_preserves_previous_connected_account(configured,monkeypatch):
    connect(monkeypatch);previous=gmail.row();secrets=dict(configured.vault)
    current=job();monkeypatch.setattr(gmail,'_job',current)
    def fail(*args):raise CredentialError()
    monkeypatch.setattr(configured.backend,'set_password',fail)
    with pytest.raises(CredentialError):gmail._store_account(current,credentials('replacement'),'other@example.org','other-sub')
    assert gmail.row()==previous and configured.vault==secrets


def test_rotation_cleanup_retries_without_deleting_new_active_token(configured,monkeypatch):
    connect(monkeypatch);old=gmail.row()['credential_ref']
    original_delete=configured.backend.delete_password
    monkeypatch.setattr(configured.backend,'delete_password',lambda *args:(_ for _ in ()).throw(CredentialError()))
    connect(monkeypatch,'synthetic-new-refresh')
    new=gmail.row()['credential_ref']
    assert new!=old and configured.vault[gmail.SERVICE+'/'+new]=='synthetic-new-refresh'
    with db.connection() as con:assert con.execute('SELECT reference FROM gmail_credential_cleanup').fetchone()[0]==old
    monkeypatch.setattr(configured.backend,'delete_password',original_delete)
    gmail.cleanup()
    assert list(configured.vault)==[gmail.SERVICE+'/'+new]


@pytest.mark.parametrize('path,host,peer',[
    ('/?code=synthetic-code','127.0.0.1:9999','127.0.0.1'),
    ('/?state=wrong&code=synthetic-code','127.0.0.1:9999','127.0.0.1'),
    ('/?state=expected&state=expected&code=x','127.0.0.1:9999','127.0.0.1'),
    ('/?state=expected&code=x','evil.example:9999','127.0.0.1'),
    ('/?state=expected&code=x','127.0.0.1:9999','192.0.2.1'),
    ('/other?state=expected&code=x','127.0.0.1:9999','127.0.0.1'),
    ('/?state=expected&code=x&error=access_denied','127.0.0.1:9999','127.0.0.1'),
    ('/?state=expected&code=x&code=y','127.0.0.1:9999','127.0.0.1'),
    ('/?state=áéí&code=x','127.0.0.1:9999','127.0.0.1'),
])
def test_callback_rejects_csrf_wrong_origin_peer_path_or_ambiguous_code(path,host,peer):
    with pytest.raises(ValueError):gmail._callback_result(path,host,peer,'expected','127.0.0.1:9999')


def test_callback_accepts_only_matching_state_and_maps_denial_without_provider_text():
    args=('127.0.0.1:9999','127.0.0.1','expected','127.0.0.1:9999')
    assert gmail._callback_result('/?state=expected&code=synthetic-code',*args)==('code','synthetic-code')
    assert gmail._callback_result('/?state=expected&error=access_denied',*args)==('error','ACCESS_DENIED')


def test_real_google_library_generates_pkce_and_only_requested_scopes(configured):
    state='synthetic-state';redirect='http://127.0.0.1:12345/'
    flow=gmail._flow(state,redirect)
    url=gmail._authorization_url(flow,state,redirect)
    params=parse_qs(urlsplit(url).query)
    assert params['code_challenge_method']==['S256']
    assert set(params['scope'][0].split())==set(gmail.SCOPES)
    assert 'https://mail.google.com/' not in params['scope'][0]
    assert params['access_type']==['offline'] and params['prompt']==['consent select_account']
    assert flow.code_verifier and 43<=len(flow.code_verifier)<=128


def test_partial_permissions_and_missing_refresh_token_cannot_replace_account(configured,monkeypatch):
    current=job();monkeypatch.setattr(gmail,'_job',current)
    partial=credentials();partial.granted_scopes=['openid']
    with pytest.raises(gmail.GmailError,match='Autorizá'):
        gmail._ensure_scopes(partial)
    with pytest.raises(gmail.GmailError,match='permanente'):
        gmail._store_account(current,credentials(None),'sender@example.org','sub')
    assert gmail.row()['status']=='NOT_CONFIGURED' and not configured.vault


@pytest.mark.parametrize('cancel_mode',['cancel','reset','superseded'])
def test_cancel_reset_or_late_callback_never_stores_authorization(configured,monkeypatch,cancel_mode):
    current=job();monkeypatch.setattr(gmail,'_job',current)
    if cancel_mode=='cancel':gmail.cancel_authorization()
    elif cancel_mode=='reset':gate.block()
    else:monkeypatch.setattr(gmail,'_job',job())
    with pytest.raises(gmail.GmailError,match='cancelada'):
        gmail._store_account(current,credentials(),'sender@example.org','sub')
    assert not configured.vault and gmail.row()['status']=='NOT_CONFIGURED'


def test_gate_change_during_vault_write_compensates_uncommitted_secret(configured,monkeypatch):
    current=job();monkeypatch.setattr(gmail,'_job',current)
    original=configured.backend.set_password
    def interrupt(*args):original(*args);gate.block()
    monkeypatch.setattr(configured.backend,'set_password',interrupt)
    with pytest.raises(gmail.GmailError):gmail._store_account(current,credentials(),'sender@example.org','sub')
    assert not configured.vault and gmail.row()['status']=='NOT_CONFIGURED'


def test_success_hook_only_runs_after_connected_commit(configured,monkeypatch):
    seen=[];gmail.set_on_connected(lambda:seen.append(gmail.row()['status']))
    connect(monkeypatch)
    assert seen==['CONNECTED']


def test_send_builds_gmail_raw_mime_and_does_not_retry_ambiguous_delivery(configured,monkeypatch):
    connect(monkeypatch);calls=[]
    class Session:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def post(self,url,**kwargs):
            calls.append((url,kwargs))
            return SimpleNamespace(status_code=200)
    monkeypatch.setattr(gmail,'_session',lambda creds:Session())
    result=gmail.send_message(message())
    assert result=={'accepted':True,'provider':'GMAIL_OAUTH2'} and len(calls)==1
    raw=base64.urlsafe_b64decode(calls[0][1]['json']['raw']).decode()
    assert 'sender@example.org' in raw and 'recipient@example.net' in raw
    assert 'synthetic-refresh-token' not in raw and 'synthetic-access-token' not in raw
    assert calls[0][1]['timeout']==gmail.HTTP_TIMEOUT
    class Timeout(Session):
        def post(self,*args,**kwargs):calls.append('timeout');raise TimeoutError('provider-body-must-not-leak')
    monkeypatch.setattr(gmail,'_session',lambda creds:Timeout())
    with pytest.raises(gmail.GmailError,match='No se pudo confirmar') as error:gmail.send_message(message())
    assert 'provider-body' not in str(error.value) and calls.count('timeout')==1


def test_invalid_grant_marks_reconnect_and_cannot_use_cached_token(configured,monkeypatch):
    creds=connect(monkeypatch);creds.valid=False
    class RefreshError(Exception):pass
    def refresh(request):raise RefreshError('unsafe-provider-description',{'error':'invalid_grant'})
    creds.refresh=refresh
    monkeypatch.setattr(gmail,'_bounded_request',lambda:object())
    with pytest.raises(gmail.GmailError,match='volver a conectar'):
        gmail.send_message(message())
    assert gmail.row()['status']=='RECONNECT_REQUIRED' and not gmail._cache
    assert gmail.public()['provider']=='GMAIL_OAUTH2' and not gmail.public()['configured']


def test_clear_without_revoke_is_local_only_and_deletes_protected_refresh(configured,monkeypatch):
    connect(monkeypatch)
    monkeypatch.setattr(gmail,'_revoke',lambda token:pytest.fail('No network revocation during reset/skip'))
    result=gmail.clear(revoke=False)
    assert not configured.vault and result['status']=='NOT_CONFIGURED' and result['revoked'] is False


def test_offline_revoke_still_removes_local_authorization(configured,monkeypatch):
    connect(monkeypatch);calls=[]
    monkeypatch.setattr(gmail,'_revoke',lambda token:calls.append(token) or False)
    result=gmail.clear()
    assert calls==['synthetic-refresh-token'] and not configured.vault
    assert result['revoked'] is False and result['status']=='NOT_CONFIGURED'


def test_client_resource_cannot_redirect_tokens_to_other_endpoints(configured):
    config=json.loads(configured.client.read_text())
    config['installed'].update(auth_uri='http://evil.invalid/auth',token_uri='http://evil.invalid/token')
    configured.client.write_text(json.dumps(config))
    safe=gmail._client_config()['installed']
    assert safe['auth_uri']==gmail.AUTH_URI and safe['token_uri']==gmail.TOKEN_URI


def test_authorization_progress_does_not_replace_persisted_account_status(configured,monkeypatch):
    current=job();current['status']='WAITING';monkeypatch.setattr(gmail,'_job',current)
    visible=gmail.public()
    assert visible['status']=='NOT_CONFIGURED' and visible['provider']=='DISABLED'
    assert visible['authorization']['in_progress'] is True


def worker_fakes(monkeypatch,*,outcome='success',creds=None):
    events=[];creds=creds or credentials()
    class Receiver:
        def __init__(self,state):self.redirect_uri='http://127.0.0.1:12345/';self.state=state
        def wait(self,cancel,deadline):
            if outcome=='denied':raise gmail.GmailError('ACCESS_DENIED')
            if outcome=='timeout':raise gmail.GmailError('AUTHORIZATION_TIMEOUT')
            if outcome=='wait':
                cancel.wait(2)
                raise gmail.GmailError('AUTHORIZATION_CANCELLED')
            return 'synthetic-authorization-code'
        def close(self):events.append('closed')
    class Flow:
        credentials=creds
        def __init__(self,state,redirect_uri):self.state,self.redirect_uri=state,redirect_uri
        def authorization_url(self,**kwargs):
            events.append(kwargs)
            params={'state':self.state,'redirect_uri':self.redirect_uri,'code_challenge_method':'S256',
                'code_challenge':'a'*43,'scope':' '.join(gmail.SCOPES)}
            return gmail.AUTH_URI+'?'+urlencode(params),self.state
        def fetch_token(self,**kwargs):events.append(kwargs)
    monkeypatch.setattr(gmail,'LoopbackReceiver',Receiver)
    monkeypatch.setattr(gmail,'_flow',Flow)
    monkeypatch.setattr(gmail,'_identity',lambda value:('sender@example.org','synthetic-sub'))
    monkeypatch.setattr(gmail.webbrowser,'open',lambda url:events.append('system-browser') or True)
    return events


def test_authorization_worker_completes_with_safe_status_and_no_tokens_in_public(configured,monkeypatch):
    events=worker_fakes(monkeypatch)
    started=gmail.start_authorization()
    assert started['status']=='AUTHORIZING'
    assert gmail.wait_authorization(2)
    visible=gmail.public()
    assert visible['status']=='CONNECTED' and visible['authorization']['status']=='COMPLETE'
    assert events[-1]=='closed' and 'system-browser' in events
    assert {'code':'synthetic-authorization-code','timeout':gmail.HTTP_TIMEOUT} in events
    assert 'synthetic-authorization-code' not in json.dumps(visible)
    assert 'synthetic-refresh-token' not in json.dumps(visible)


@pytest.mark.parametrize('outcome,error_code',[('denied','ACCESS_DENIED'),('timeout','AUTHORIZATION_TIMEOUT')])
def test_denied_or_timed_out_authorization_closes_listener_and_preserves_previous_sender(configured,monkeypatch,outcome,error_code):
    connect(monkeypatch);previous=gmail.row();vault=dict(configured.vault)
    events=worker_fakes(monkeypatch,outcome=outcome)
    gmail.start_authorization();assert gmail.wait_authorization(2)
    assert gmail.public()['authorization']['error_code']==error_code
    assert gmail.row()==previous and configured.vault==vault and events[-1]=='closed'


def test_cancelling_pending_browser_authorization_stops_worker_without_late_writes(configured,monkeypatch):
    events=worker_fakes(monkeypatch,outcome='wait')
    gmail.start_authorization()
    with pytest.raises(gmail.GmailError,match='curso'):gmail.start_authorization()
    gmail.cancel_authorization();assert gmail.wait_authorization(2)
    assert gmail.public()['authorization']['status']=='CANCELLED' and events[-1]=='closed'
    assert gmail.row()['status']=='NOT_CONFIGURED' and not configured.vault


@pytest.mark.parametrize('verified,email,sub',[(False,'sender@example.org','sub'),(True,'bad\r\nemail','sub'),(True,'sender@example.org','bad\nsub')])
def test_identity_requires_verified_canonical_email_and_safe_subject(configured,monkeypatch,verified,email,sub):
    class Session:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def get(self,url,timeout):
            assert url==gmail.USERINFO_URI and timeout==gmail.HTTP_TIMEOUT
            return SimpleNamespace(status_code=200,json=lambda:{'email_verified':verified,'email':email,'sub':sub})
    monkeypatch.setattr(gmail,'_session',lambda value:Session())
    with pytest.raises(gmail.GmailError,match='identidad'):gmail._identity(credentials())


def test_gmail_401_requires_reconnection_without_retrying_delivery(configured,monkeypatch):
    connect(monkeypatch);calls=[]
    class Session:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def post(self,*args,**kwargs):
            calls.append(1)
            return SimpleNamespace(status_code=401,json=lambda:{'error':{'message':'unsafe-provider-body'}})
    monkeypatch.setattr(gmail,'_session',lambda value:Session())
    with pytest.raises(gmail.GmailError,match='volver a conectar') as error:gmail.send_message(message())
    assert 'unsafe-provider-body' not in str(error.value)
    assert calls==[1] and gmail.row()['status']=='RECONNECT_REQUIRED'


def test_library_debug_tokens_cannot_propagate_to_operational_root_logs(configured,caplog):
    import logging
    gmail._quiet_libraries()
    with caplog.at_level(logging.DEBUG):
        logging.getLogger('requests_oauthlib.oauth2_session').debug('synthetic-sensitive-token-body')
        logging.getLogger('oauthlib.oauth2.rfc6749.parameters').debug('synthetic-authorization-code')
    assert 'synthetic-sensitive-token-body' not in caplog.text and 'synthetic-authorization-code' not in caplog.text


def test_refresh_token_rotation_is_saved_as_new_vault_revision_and_survives_cache_clear(configured,monkeypatch):
    creds=connect(monkeypatch);old=gmail.row()['credential_ref'];creds.valid=False
    def refresh(request):creds.refresh_token='synthetic-rotated-refresh';creds.valid=True
    creds.refresh=refresh
    monkeypatch.setattr(gmail,'_bounded_request',lambda:object())
    class Session:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def post(self,*args,**kwargs):return SimpleNamespace(status_code=200)
    monkeypatch.setattr(gmail,'_session',lambda value:Session())
    gmail.send_message(message())
    current=gmail.row()['credential_ref']
    assert current!=old and gmail.get_secret(current)=='synthetic-rotated-refresh'
    assert gmail.SERVICE+'/'+old not in configured.vault
    gmail.clear_cache()
    seen=[]
    class RestartedCredentials:
        valid=False
        def __init__(self,**kwargs):
            seen.append(kwargs['refresh_token']);self.refresh_token=kwargs['refresh_token']
        def refresh(self,request):self.valid=True
    import google.oauth2.credentials
    monkeypatch.setattr(google.oauth2.credentials,'Credentials',RestartedCredentials)
    gmail.send_message(message())
    assert seen==['synthetic-rotated-refresh']


def test_rotated_refresh_storage_failure_requires_reconnect_without_sending(configured,monkeypatch):
    creds=connect(monkeypatch);previous=gmail.row()['credential_ref'];creds.valid=False
    def refresh(request):creds.refresh_token='synthetic-rotated-refresh';creds.valid=True
    creds.refresh=refresh
    monkeypatch.setattr(gmail,'_bounded_request',lambda:object())
    monkeypatch.setattr(configured.backend,'set_password',lambda *args:(_ for _ in ()).throw(CredentialError()))
    monkeypatch.setattr(gmail,'_session',lambda value:pytest.fail('Do not send with an unpersisted rotated authorization'))
    with pytest.raises(gmail.GmailError,match='Windows'):gmail.send_message(message())
    assert gmail.row()['status']=='RECONNECT_REQUIRED' and gmail.row()['credential_ref']==previous
    assert list(configured.vault.values())==['synthetic-refresh-token']


def test_disconnect_waits_for_inflight_send_and_then_prevents_further_delivery(configured,monkeypatch):
    connect(monkeypatch);entered=threading.Event();release=threading.Event();cleared=threading.Event();errors=[]
    class Session:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def post(self,*args,**kwargs):
            entered.set()
            assert release.wait(2)
            return SimpleNamespace(status_code=200)
    monkeypatch.setattr(gmail,'_session',lambda value:Session())
    def send():
        try:gmail.send_message(message())
        except BaseException as exc:errors.append(exc)
    def clear():
        try:gmail.clear(revoke=False);cleared.set()
        except BaseException as exc:errors.append(exc)
    sending=threading.Thread(target=send);sending.start();assert entered.wait(1)
    clearing=threading.Thread(target=clear);clearing.start()
    assert not cleared.wait(.05)
    release.set();sending.join(2);clearing.join(2)
    assert not errors and not sending.is_alive() and not clearing.is_alive()
    assert cleared.is_set() and gmail.row()['status']=='NOT_CONFIGURED'
    with pytest.raises(gmail.GmailError,match='Conectá'):gmail.send_message(message())


def test_new_sender_commit_waits_for_old_sender_delivery(configured,monkeypatch):
    connect(monkeypatch);entered=threading.Event();release=threading.Event();committed=threading.Event();errors=[]
    new_job=job();monkeypatch.setattr(gmail,'_job',new_job)
    class Session:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def post(self,*args,**kwargs):entered.set();assert release.wait(2);return SimpleNamespace(status_code=200)
    monkeypatch.setattr(gmail,'_session',lambda value:Session())
    def send():
        try:gmail.send_message(message())
        except BaseException as exc:errors.append(exc)
    def commit():
        try:gmail._store_account(new_job,credentials('new-refresh'),'new@example.org','new-sub');committed.set()
        except BaseException as exc:errors.append(exc)
    sending=threading.Thread(target=send);sending.start();assert entered.wait(1)
    connecting=threading.Thread(target=commit);connecting.start()
    assert not committed.wait(.05) and gmail.sender_email()=='sender@example.org'
    release.set();sending.join(2);connecting.join(2)
    assert not errors and gmail.sender_email()=='new@example.org'


def test_gmail_service_disabled_error_is_actionable_and_does_not_revoke_valid_grant(configured,monkeypatch):
    connect(monkeypatch)
    class Session:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def post(self,*args,**kwargs):
            return SimpleNamespace(status_code=403,json=lambda:{'error':{'details':[
                {'@type':'type.googleapis.com/google.rpc.ErrorInfo','reason':'SERVICE_DISABLED',
                 'metadata':{'consumer':'projects/synthetic-private-project'}}]}})
    monkeypatch.setattr(gmail,'_session',lambda value:Session())
    with pytest.raises(gmail.GmailError,match='Habilitá Gmail API') as error:gmail.send_message(message())
    assert 'synthetic-private-project' not in str(error.value)
    assert gmail.row()['status']=='CONNECTED' and gmail.row()['last_error_code']=='GMAIL_API_NOT_ENABLED'


def test_disconnect_cancels_authorization_started_while_waiting_for_send_lock(configured,monkeypatch):
    connect(monkeypatch)
    first_cancelled=threading.Event();errors=[]
    original_cancel=gmail.cancel_authorization
    def observed_cancel():
        result=original_cancel();first_cancelled.set();return result
    monkeypatch.setattr(gmail,'cancel_authorization',observed_cancel)
    def clear():
        try:gmail.clear(revoke=False)
        except BaseException as exc:errors.append(exc)
    with gmail._send_lock:
        clearing=threading.Thread(target=clear);clearing.start()
        assert first_cancelled.wait(1)
        newer=job();newer['status']='WAITING'
        with gmail._auth_lock:monkeypatch.setattr(gmail,'_job',newer)
    clearing.join(2)
    assert not clearing.is_alive() and not errors
    assert newer['cancel'].is_set() and gmail.row()['status']=='NOT_CONFIGURED'
    with pytest.raises(gmail.GmailError,match='cancelada'):
        gmail._store_account(newer,credentials('late-token'),'late@example.org','late-sub')
    assert not configured.vault
