"""Google desktop authorization and Gmail sending with Windows-only token storage.

Only the refresh token persists, in Windows Credential Manager. Authorization
codes, PKCE/state and access tokens stay in memory. Neither public() nor errors
expose credentials, authorization URLs or provider response bodies.
"""
from __future__ import annotations

import base64
from datetime import datetime
from email import policy
from email.utils import parseaddr
import hmac
from http.server import HTTPServer, BaseHTTPRequestHandler
import ipaddress
import json
import logging
from pathlib import Path
import re
import secrets
import threading
import time
from urllib.parse import parse_qs, urlsplit
import uuid
import webbrowser

from . import database as db
from .app_paths import credential_service
from .camera_credentials import _backend, CredentialError
from .camera_service import LOCK
from .operation_gate import gate
from .operational_logs import technical

SERVICE=credential_service('GmailOAuth2')
REFERENCE=re.compile(r'gmail/[a-f0-9]{32}/[a-f0-9]{32}')
CLIENT_FILE=Path(__file__).resolve().parent/'assets/google-desktop-client.json'
AUTH_URI='https://accounts.google.com/o/oauth2/v2/auth'
TOKEN_URI='https://oauth2.googleapis.com/token'
REVOKE_URI='https://oauth2.googleapis.com/revoke'
USERINFO_URI='https://openidconnect.googleapis.com/v1/userinfo'
SEND_URI='https://gmail.googleapis.com/gmail/v1/users/me/messages/send'
SCOPES=('openid','https://www.googleapis.com/auth/userinfo.email','https://www.googleapis.com/auth/gmail.send')
HTTP_TIMEOUT=10
AUTH_TIMEOUT=180
_auth_lock=threading.RLock()
_send_lock=threading.RLock()
_cache_lock=threading.Lock()
_job=None
_cache={}
_on_connected=None

MESSAGES={
    'CLIENT_NOT_CONFIGURED':'Falta configurar el cliente Google de VisionWarden.',
    'CLIENT_CONFIG_INVALID':'La configuración del cliente Google no es válida.',
    'OAUTH_DEPENDENCY_MISSING':'Faltan las dependencias de autorización de Google.',
    'AUTHORIZATION_BUSY':'Ya hay una conexión con Google en curso.',
    'AUTHORIZATION_CANCELLED':'La conexión con Google fue cancelada.',
    'AUTHORIZATION_TIMEOUT':'La conexión con Google venció. Intentá nuevamente.',
    'ACCESS_DENIED':'Google no recibió autorización para conectar esta cuenta.',
    'AUTHORIZATION_FAILED':'No se pudo completar la conexión con Google.',
    'GOOGLE_PERMISSION_MISSING':'Autorizá el envío de correo para conectar la cuenta.',
    'IDENTITY_NOT_VERIFIED':'No se pudo verificar la identidad de la cuenta remitente.',
    'REFRESH_TOKEN_MISSING':'Google no entregó autorización permanente. Intentá conectar nuevamente.',
    'NOT_CONNECTED':'Conectá una cuenta de Google para enviar correo.',
    'RECONNECT_REQUIRED':'La autorización de Google requiere volver a conectar la cuenta.',
    'TOKEN_UNAVAILABLE':'No se pudo recuperar la autorización protegida por Windows.',
    'GOOGLE_TEMPORARILY_UNAVAILABLE':'No se pudo contactar con Google. Intentá más tarde.',
    'GMAIL_API_NOT_ENABLED':'Habilitá Gmail API en el proyecto de Google Cloud.',
    'GMAIL_RATE_LIMITED':'Google limitó temporalmente el envío de correo.',
    'GMAIL_SEND_UNCONFIRMED':'No se pudo confirmar el envío del correo. No se reintentó automáticamente.',
    'GMAIL_SEND_FAILED':'Google no aceptó el correo.',
    'ACCOUNT_CHANGED':'La cuenta remitente cambió. Intentá nuevamente.',
    'RESET_PENDING':'Hay un restablecimiento de datos pendiente.',
}


class GmailError(RuntimeError):
    def __init__(self,error_code):
        self.error_code=error_code if error_code in MESSAGES else 'AUTHORIZATION_FAILED'
        super().__init__(MESSAGES[self.error_code])


def _quiet_libraries():
    # OAuth libraries can debug-log token request/response bodies. Our structured
    # technical logger supplies only safe event codes instead.
    prefixes=('oauthlib','requests_oauthlib','google_auth_oauthlib','google.auth','google.oauth2')
    names=set(prefixes)|{'oauthlib.oauth2.rfc6749.parameters','requests_oauthlib.oauth2_session'}
    names.update(name for name in tuple(logging.root.manager.loggerDict)
                 if any(name==prefix or name.startswith(prefix+'.') for prefix in prefixes))
    for name in names:
        logger=logging.getLogger(name)
        logger.disabled=True
        logger.propagate=False
        if not any(isinstance(item,logging.NullHandler) for item in logger.handlers):
            logger.addHandler(logging.NullHandler())


def _client_config():
    try:
        data=json.loads(CLIENT_FILE.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        raise GmailError('CLIENT_NOT_CONFIGURED') from None
    except (OSError,ValueError,TypeError):
        raise GmailError('CLIENT_CONFIG_INVALID') from None
    installed=data.get('installed') if isinstance(data,dict) else None
    if not isinstance(installed,dict):raise GmailError('CLIENT_CONFIG_INVALID')
    client_id=installed.get('client_id')
    secret=installed.get('client_secret')
    if (not isinstance(client_id,str) or not re.fullmatch(r'[A-Za-z0-9._-]+\.apps\.googleusercontent\.com',client_id)
        or not isinstance(secret,str) or not secret or len(secret)>4096 or any(ord(c)<32 for c in secret)):
        raise GmailError('CLIENT_CONFIG_INVALID')
    # Never accept endpoints from an arbitrary imported JSON file.
    return {'installed':{'client_id':client_id,'client_secret':secret,'auth_uri':AUTH_URI,
        'token_uri':TOKEN_URI,'redirect_uris':['http://127.0.0.1']}}


def row():
    with db.connection() as con:
        record=con.execute('SELECT * FROM gmail_oauth_settings WHERE id=1').fetchone()
    if record is None:raise GmailError('NOT_CONNECTED')
    return dict(record)


def _now():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def get_secret(reference):
    if not reference:return None
    if not REFERENCE.fullmatch(reference):raise CredentialError()
    try:return _backend().get_password(f'{SERVICE}/{reference}','oauth2')
    except Exception:raise CredentialError() from None


def delete_secret(reference):
    if not REFERENCE.fullmatch(reference):raise CredentialError()
    try:
        vault=_backend();target=f'{SERVICE}/{reference}'
        if vault.get_password(target,'oauth2') is not None:vault.delete_password(target,'oauth2')
    except Exception:raise CredentialError() from None


def list_references():
    try:
        _backend()
        from keyring.backends.Windows import win32cred
        try:records=win32cred.CredEnumerate(Filter=f'{SERVICE}/gmail/*')
        except Exception as exc:
            if getattr(exc,'winerror',None)==1168:return set()
            raise
        return {record['TargetName'][len(SERVICE)+1:] for record in records
            if record['TargetName'].startswith(SERVICE+'/') and REFERENCE.fullmatch(record['TargetName'][len(SERVICE)+1:])}
    except Exception:raise CredentialError() from None


def cleanup():
    with LOCK,db.connection() as con:
        active=con.execute('SELECT credential_ref FROM gmail_oauth_settings WHERE id=1').fetchone()[0]
        for (reference,) in con.execute('SELECT reference FROM gmail_credential_cleanup').fetchall():
            if reference!=active:
                try:delete_secret(reference)
                except CredentialError:
                    technical('mail_error');continue
            con.execute('DELETE FROM gmail_credential_cleanup WHERE reference=?',(reference,))


def _authorization_public():
    with _auth_lock:
        if _job is None:return {'in_progress':False,'status':'IDLE','error_code':None}
        return {'in_progress':_job['status'] in {'WAITING','EXCHANGING'},
            'status':_job['status'],'error_code':_job.get('error_code'),
            'operation_id':_job['id']}


def public():
    config=row()
    try:_client_config();client_configured=True;client_error=None
    except GmailError as exc:client_configured=False;client_error=exc.error_code
    status=config['status']
    return dict(provider='GMAIL_OAUTH2' if status!='NOT_CONFIGURED' else 'DISABLED',
        status=status,email=config.get('email') or None,
        configured=bool(status=='CONNECTED' and config.get('credential_ref') and config.get('email') and client_configured),
        client_configured=client_configured,client_error_code=client_error,
        last_error_code=config.get('last_error_code'),authorization=_authorization_public())


def connected():
    return public()['configured']


def sender_email():
    return row().get('email') or None


def set_on_connected(handler):
    global _on_connected
    _on_connected=handler


def _callback_result(path,host,peer,state,authority):
    try:
        if len(path)>16384 or not ipaddress.ip_address(peer).is_loopback or host!=authority:raise ValueError()
        parsed=urlsplit(path)
        if parsed.path!='/' or parsed.scheme or parsed.netloc or parsed.fragment:raise ValueError()
        values=parse_qs(parsed.query,keep_blank_values=True)
        states=values.get('state',[])
        if (len(states)!=1 or len(states[0])>256 or not states[0].isascii() or
            not hmac.compare_digest(states[0].encode(),state.encode())):raise ValueError()
        codes,errors=values.get('code',[]),values.get('error',[])
        if len(codes)==1 and codes[0] and not errors:return ('code',codes[0])
        if len(errors)==1 and not codes:return ('error','ACCESS_DENIED' if errors[0]=='access_denied' else 'AUTHORIZATION_FAILED')
    except (ValueError,TypeError):pass
    raise ValueError('Respuesta de autorización no válida.')


class LoopbackReceiver:
    """A quiet IPv4 loopback receiver with state and strict Host/path checks."""
    def __init__(self,state):
        self.state=state
        self.result=None
        owner=self
        class QuietServer(HTTPServer):
            def get_request(self):
                connection,address=super().get_request()
                connection.settimeout(2)
                return connection,address
            def handle_error(self,request,client_address):
                technical('mail_error')
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):
                try:owner.result=_callback_result(self.path,self.headers.get('Host'),self.client_address[0],owner.state,owner.authority)
                except ValueError:return self.respond(400,'Respuesta de autorización no válida.')
                self.respond(200,'Autorización recibida. Podés cerrar esta pestaña y volver a VisionWarden.')
            def respond(self,status,message):
                data=('<!doctype html><html lang="es"><meta charset="utf-8"><title>VisionWarden</title><p>'+message+'</p></html>').encode('utf-8')
                self.send_response(status)
                self.send_header('Content-Type','text/html; charset=utf-8')
                self.send_header('Content-Length',str(len(data)))
                self.send_header('Cache-Control','no-store')
                self.send_header('Referrer-Policy','no-referrer')
                self.send_header('Content-Security-Policy',"default-src 'none'")
                self.end_headers()
                try:self.wfile.write(data)
                except OSError:pass
        self.server=QuietServer(('127.0.0.1',0),Handler)
        self.server.timeout=.25
        self.authority=f'127.0.0.1:{self.server.server_port}'
        self.redirect_uri=f'http://{self.authority}/'

    def wait(self,cancel,deadline):
        while self.result is None:
            if cancel.is_set():raise GmailError('AUTHORIZATION_CANCELLED')
            if time.monotonic()>=deadline:raise GmailError('AUTHORIZATION_TIMEOUT')
            self.server.handle_request()
        if cancel.is_set():raise GmailError('AUTHORIZATION_CANCELLED')
        if time.monotonic()>=deadline:raise GmailError('AUTHORIZATION_TIMEOUT')
        kind,value=self.result
        if kind=='error':raise GmailError(value)
        return value

    def close(self):
        self.server.server_close()


def _flow(state,redirect_uri):
    try:from google_auth_oauthlib.flow import Flow
    except ImportError:raise GmailError('OAUTH_DEPENDENCY_MISSING') from None
    _quiet_libraries()
    flow=Flow.from_client_config(_client_config(),scopes=list(SCOPES),state=state,
        autogenerate_code_verifier=True)
    flow.redirect_uri=redirect_uri
    return flow


def _authorization_url(flow,state,redirect_uri):
    url,returned_state=flow.authorization_url(access_type='offline',prompt='consent select_account',include_granted_scopes='false')
    parsed=urlsplit(url)
    values=parse_qs(parsed.query)
    if (parsed.scheme!='https' or parsed.netloc!='accounts.google.com' or parsed.path!='/o/oauth2/v2/auth'
        or not hmac.compare_digest(str(returned_state),state)
        or values.get('state')!=[state] or values.get('redirect_uri')!=[redirect_uri]
        or values.get('code_challenge_method')!=['S256']
        or not re.fullmatch(r'[A-Za-z0-9_-]{43}',values.get('code_challenge',[''])[0])
        or set(values.get('scope',[''])[0].split())!=set(SCOPES)):
        raise GmailError('AUTHORIZATION_FAILED')
    return url


def _bounded_request():
    from google.auth.transport.requests import Request
    _quiet_libraries()
    request=Request()
    def bounded(*args,**kwargs):
        kwargs['timeout']=HTTP_TIMEOUT
        return request(*args,**kwargs)
    return bounded


def _session(credentials):
    from google.auth.transport.requests import AuthorizedSession
    _quiet_libraries()
    return AuthorizedSession(credentials,auth_request=_bounded_request(),max_refresh_attempts=0)


def _identity(credentials):
    with _session(credentials) as session:
        response=session.get(USERINFO_URI,timeout=HTTP_TIMEOUT)
        if response.status_code!=200:raise GmailError('IDENTITY_NOT_VERIFIED')
        try:data=response.json()
        except ValueError:raise GmailError('IDENTITY_NOT_VERIFIED') from None
    email=data.get('email');sub=data.get('sub')
    if (data.get('email_verified') is not True or not isinstance(email,str) or len(email)>254
        or not re.fullmatch(r'[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+',email)
        or not isinstance(sub,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,255}',sub)):
        raise GmailError('IDENTITY_NOT_VERIFIED')
    return email,sub


def _ensure_scopes(credentials):
    granted=getattr(credentials,'granted_scopes',None) or getattr(credentials,'scopes',None) or ()
    normalized=set(granted)
    if 'email' in normalized:normalized.add('https://www.googleapis.com/auth/userinfo.email')
    if not set(SCOPES).issubset(normalized):raise GmailError('GOOGLE_PERMISSION_MISSING')


def _still_current(job):
    return _job is job and not job['cancel'].is_set() and not gate.blocked


def _store_account(job,credentials,email,sub):
    refresh=credentials.refresh_token
    if not isinstance(refresh,str) or not refresh:raise GmailError('REFRESH_TOKEN_MISSING')
    with _send_lock,LOCK,_auth_lock:
        if not _still_current(job):raise GmailError('AUTHORIZATION_CANCELLED')
        old_ref=row()['credential_ref']
        namespace=old_ref.rsplit('/',1)[0] if old_ref else 'gmail/'+uuid.uuid4().hex
        reference=namespace+'/'+uuid.uuid4().hex
        with db.connection() as con:con.execute('INSERT INTO gmail_credential_cleanup VALUES (?)',(reference,))
        try:_backend().set_password(f'{SERVICE}/{reference}','oauth2',refresh)
        except Exception:
            cleanup();raise CredentialError() from None
        try:
            if not _still_current(job):raise GmailError('AUTHORIZATION_CANCELLED')
            with db.connection() as con:
                now=_now()
                con.execute("UPDATE gmail_oauth_settings SET email=?,google_sub=?,credential_ref=?,status='CONNECTED',connected_at=?,updated_at=?,last_error_code=NULL WHERE id=1",
                    (email,sub,reference,now,now))
                con.execute('DELETE FROM gmail_credential_cleanup WHERE reference=?',(reference,))
                if old_ref:con.execute('INSERT OR IGNORE INTO gmail_credential_cleanup VALUES (?)',(old_ref,))
        except Exception:
            cleanup();raise
        with _cache_lock:
            _cache.clear();_cache[reference]=credentials
        job.update(status='COMPLETE',error_code=None)
        # Root uses this to retire the previous SMTP secret only after success.
        if _on_connected:
            try:_on_connected()
            except Exception:technical('mail_error')
        cleanup()


def _worker(job):
    receiver=None
    try:
        state=secrets.token_urlsafe(32)
        receiver=LoopbackReceiver(state)
        flow=_flow(state,receiver.redirect_uri)
        url=_authorization_url(flow,state,receiver.redirect_uri)
        if not _still_current(job):raise GmailError('AUTHORIZATION_CANCELLED')
        if not webbrowser.open(url):raise GmailError('AUTHORIZATION_FAILED')
        code=receiver.wait(job['cancel'],job['deadline'])
        with _auth_lock:
            if not _still_current(job):raise GmailError('AUTHORIZATION_CANCELLED')
            job['status']='EXCHANGING'
        flow.fetch_token(code=code,timeout=HTTP_TIMEOUT)
        credentials=flow.credentials
        _ensure_scopes(credentials)
        if not credentials.refresh_token:raise GmailError('REFRESH_TOKEN_MISSING')
        email,sub=_identity(credentials)
        _store_account(job,credentials,email,sub)
    except Exception as exc:
        code=exc.error_code if isinstance(exc,GmailError) else 'TOKEN_UNAVAILABLE' if isinstance(exc,CredentialError) else 'AUTHORIZATION_FAILED'
        with _auth_lock:
            if _job is job and job['status']!='COMPLETE':
                job.update(status='CANCELLED' if job['cancel'].is_set() or code=='AUTHORIZATION_CANCELLED' else 'ERROR',error_code=code)
    finally:
        if receiver is not None:
            try:receiver.close()
            except OSError:technical('mail_error')


def start_authorization():
    global _job
    if gate.blocked:raise GmailError('RESET_PENDING')
    _client_config()
    with _auth_lock:
        if _job and (_job['status'] in {'WAITING','EXCHANGING'} or
            (_job.get('thread') and _job['thread'].is_alive())):raise GmailError('AUTHORIZATION_BUSY')
        job=dict(id=uuid.uuid4().hex,status='WAITING',error_code=None,cancel=threading.Event(),deadline=time.monotonic()+AUTH_TIMEOUT)
        thread=threading.Thread(target=_worker,args=(job,),name='VisionWarden-Google-Authorization',daemon=True)
        job['thread']=thread;_job=job
        thread.start()
        return {'status':'AUTHORIZING','operation_id':job['id'],'expires_in':AUTH_TIMEOUT}


def cancel_authorization():
    with _auth_lock:
        if _job and _job['status'] in {'WAITING','EXCHANGING'}:
            _job['cancel'].set();_job.update(status='CANCELLED',error_code='AUTHORIZATION_CANCELLED')
    return _authorization_public()


def wait_authorization(timeout=12):
    with _auth_lock:thread=_job.get('thread') if _job else None
    if thread and thread is not threading.current_thread():thread.join(timeout)
    return not bool(thread and thread.is_alive())


def _set_error(code,reference,*,reauth=False):
    with LOCK,db.connection() as con:
        if reauth:
            con.execute("UPDATE gmail_oauth_settings SET status='RECONNECT_REQUIRED',last_error_code=?,updated_at=? WHERE id=1 AND credential_ref=?",(code,_now(),reference))
        else:con.execute('UPDATE gmail_oauth_settings SET last_error_code=?,updated_at=? WHERE id=1 AND credential_ref=?',(code,_now(),reference))
    if reauth:
        with _cache_lock:_cache.pop(reference,None)


def _invalid_refresh(exc):
    if getattr(exc,'error',None)=='invalid_grant':return True
    return any(isinstance(value,dict) and value.get('error')=='invalid_grant' for value in getattr(exc,'args',()))


def _credentials(config):
    reference=config['credential_ref']
    with _cache_lock:credentials=_cache.get(reference)
    if credentials is None:
        try:refresh=get_secret(reference)
        except CredentialError:
            _set_error('TOKEN_UNAVAILABLE',reference)
            raise GmailError('TOKEN_UNAVAILABLE') from None
        if not refresh:
            _set_error('RECONNECT_REQUIRED',reference,reauth=True)
            raise GmailError('RECONNECT_REQUIRED')
        client=_client_config()['installed']
        from google.oauth2.credentials import Credentials
        credentials=Credentials(token=None,refresh_token=refresh,token_uri=TOKEN_URI,
            client_id=client['client_id'],client_secret=client['client_secret'],scopes=list(SCOPES))
        with _cache_lock:_cache[reference]=credentials
    if not credentials.valid:
        previous_refresh=credentials.refresh_token
        try:credentials.refresh(_bounded_request())
        except Exception as exc:
            if _invalid_refresh(exc):
                _set_error('RECONNECT_REQUIRED',reference,reauth=True)
                raise GmailError('RECONNECT_REQUIRED') from None
            _set_error('GOOGLE_TEMPORARILY_UNAVAILABLE',reference)
            raise GmailError('GOOGLE_TEMPORARILY_UNAVAILABLE') from None
        if credentials.refresh_token and credentials.refresh_token!=previous_refresh:
            _store_rotated_refresh(config,credentials)
    return credentials


def _store_rotated_refresh(config,credentials):
    """Persist provider token rotation before using the refreshed credentials."""
    with _send_lock,LOCK:
        previous=config['credential_ref']
        current=row()
        if gate.blocked:raise GmailError('RESET_PENDING')
        if current['credential_ref']!=previous or current['status']!='CONNECTED':
            raise GmailError('ACCOUNT_CHANGED')
        reference=previous.rsplit('/',1)[0]+'/'+uuid.uuid4().hex
        with db.connection() as con:con.execute('INSERT INTO gmail_credential_cleanup VALUES (?)',(reference,))
        try:_backend().set_password(f'{SERVICE}/{reference}','oauth2',credentials.refresh_token)
        except Exception:
            cleanup()
            _set_error('TOKEN_UNAVAILABLE',previous,reauth=True)
            raise GmailError('TOKEN_UNAVAILABLE') from None
        try:
            with db.connection() as con:
                con.execute('UPDATE gmail_oauth_settings SET credential_ref=?,updated_at=? WHERE id=1 AND credential_ref=?',
                    (reference,_now(),previous))
                con.execute('DELETE FROM gmail_credential_cleanup WHERE reference=?',(reference,))
                con.execute('INSERT OR IGNORE INTO gmail_credential_cleanup VALUES (?)',(previous,))
        except Exception:
            cleanup()
            _set_error('TOKEN_UNAVAILABLE',previous,reauth=True)
            raise GmailError('TOKEN_UNAVAILABLE') from None
        with _cache_lock:
            _cache.pop(previous,None);_cache[reference]=credentials
        config['credential_ref']=reference
        cleanup()


def _response_reason(response):
    try:
        data=response.json().get('error',{})
        errors=data.get('errors',[])
        if errors:return errors[0].get('reason','')
        for detail in data.get('details',[]):
            if detail.get('@type')=='type.googleapis.com/google.rpc.ErrorInfo':return detail.get('reason','')
    except (ValueError,AttributeError,TypeError):pass
    return ''


def send_message(message):
    if gate.blocked:raise GmailError('RESET_PENDING')
    with _send_lock:
        config=row()
        if config['status']=='RECONNECT_REQUIRED':raise GmailError('RECONNECT_REQUIRED')
        if config['status']!='CONNECTED' or not config.get('credential_ref'):raise GmailError('NOT_CONNECTED')
        if len(message.get_all('From',[]))!=1 or parseaddr(str(message['From']))[1].casefold()!=str(config['email']).casefold():
            raise GmailError('ACCOUNT_CHANGED')
        credentials=_credentials(config)
        current=row()
        if current['credential_ref']!=config['credential_ref'] or current['status']!='CONNECTED':
            raise GmailError('ACCOUNT_CHANGED')
        raw=base64.urlsafe_b64encode(message.as_bytes(policy=policy.SMTP)).decode('ascii')
        try:
            with _session(credentials) as session:
                response=session.post(SEND_URI,json={'raw':raw},timeout=HTTP_TIMEOUT)
        except Exception:
            _set_error('GMAIL_SEND_UNCONFIRMED',config['credential_ref'])
            raise GmailError('GMAIL_SEND_UNCONFIRMED') from None
        if response.status_code!=200:
            reason=_response_reason(response)
            if response.status_code==401:code='RECONNECT_REQUIRED'
            elif reason in {'accessNotConfigured','serviceDisabled','SERVICE_DISABLED'}:code='GMAIL_API_NOT_ENABLED'
            elif reason in {'insufficientPermissions','authError','ACCESS_TOKEN_SCOPE_INSUFFICIENT'}:code='GOOGLE_PERMISSION_MISSING'
            elif response.status_code==429 or reason in {'rateLimitExceeded','userRateLimitExceeded','dailyLimitExceeded','RATE_LIMIT_EXCEEDED','QUOTA_EXCEEDED'}:code='GMAIL_RATE_LIMITED'
            elif response.status_code>=500:code='GMAIL_SEND_UNCONFIRMED'
            else:code='GMAIL_SEND_FAILED'
            _set_error(code,config['credential_ref'],reauth=code in {'RECONNECT_REQUIRED','GOOGLE_PERMISSION_MISSING'})
            raise GmailError(code)
        _set_error(None,config['credential_ref'])
        return {'accepted':True,'provider':'GMAIL_OAUTH2'}


def _revoke(refresh):
    try:
        import requests
        response=requests.post(REVOKE_URI,data={'token':refresh},headers={'Content-Type':'application/x-www-form-urlencoded'},timeout=HTTP_TIMEOUT)
        return response.status_code==200
    except Exception:return False


def clear(*,revoke=True):
    cancel_authorization()
    with _send_lock,LOCK,_auth_lock:
        # Cancel again after waiting for any in-flight send: a new authorization
        # may have started during that wait and must not reconnect after clear.
        cancel_authorization()
        config=row();reference=config['credential_ref'];refresh=None
        if revoke and reference:
            try:refresh=get_secret(reference)
            except CredentialError:pass
        with db.connection() as con:
            if reference:con.execute('INSERT OR IGNORE INTO gmail_credential_cleanup VALUES (?)',(reference,))
            con.execute("UPDATE gmail_oauth_settings SET email='',google_sub='',credential_ref=NULL,status='NOT_CONFIGURED',connected_at=NULL,updated_at=?,last_error_code=NULL WHERE id=1",(_now(),))
        with _cache_lock:_cache.clear()
        cleanup()
        # Keep new authorizations serialized until revocation completes. Otherwise
        # revoking the old Google grant could invalidate a just-connected token.
        revoked=_revoke(refresh) if refresh else False
    result=public();result['revoked']=revoked
    return result


def clear_cache():
    """Reset integration can discard memory tokens without network requests."""
    with _cache_lock:_cache.clear()
