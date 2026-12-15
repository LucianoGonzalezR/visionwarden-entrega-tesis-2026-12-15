"""Per-install sender configuration with immutable Windows Vault revisions."""
import os
import re
import uuid
from pydantic import BaseModel, Field
from . import database as db
from .camera_credentials import _backend, CredentialError
from .camera_service import LOCK
from .app_paths import credential_service, desktop_mode
from .operational_logs import technical

SERVICE = credential_service('SMTP')
REFERENCE = re.compile(r'smtp/[a-f0-9]{32}/[a-f0-9]{32}')
SETUP_KEY = 'initial_setup_completed'


class SetupCompletion(BaseModel):
    skip_email: bool = False


def setup_status():
    with db.connection() as con:
        completed = con.execute('SELECT value FROM operational_state WHERE key=?', (SETUP_KEY,)).fetchone()
    # An upgrade must preserve an already configured sender without prompting again.
    configured = row()['mode'] == 'SMTP' and public()['configured']
    complete = bool(completed and completed[0] == '1') or configured
    return {'desktop': desktop_mode(), 'required': desktop_mode() and not complete,
            'completed': complete, 'sender_configured': bool(configured)}


def complete_setup(payload):
    with LOCK:
        if not payload.skip_email and not setup_status()['sender_configured']:
            raise ValueError('Guardá una cuenta remitente o elegí continuar sin correo')
        with db.connection() as con:
            con.execute('INSERT OR REPLACE INTO operational_state(key,value) VALUES (?,?)', (SETUP_KEY, '1'))
    return setup_status()


class SMTPUpdate(BaseModel):
    host: str = Field(min_length=1,max_length=253)
    port: int = Field(default=587,ge=1,le=65535)
    username: str = Field(min_length=1,max_length=254)
    sender_email: str = Field(min_length=3,max_length=254)
    password: str | None = Field(default=None,min_length=1,max_length=256)


def row():
    with db.connection() as con:
        return dict(con.execute('SELECT * FROM smtp_settings WHERE id=1').fetchone())


def get_secret(reference):
    if not reference:return None
    if not REFERENCE.fullmatch(reference):raise CredentialError()
    try:return _backend().get_password(f'{SERVICE}/{reference}','smtp')
    except Exception:raise CredentialError() from None


def delete_secret(reference):
    if not REFERENCE.fullmatch(reference):raise CredentialError()
    try:
        vault=_backend();target=f'{SERVICE}/{reference}'
        if vault.get_password(target,'smtp') is not None:vault.delete_password(target,'smtp')
    except Exception:raise CredentialError() from None


def list_references():
    try:
        _backend()
        from keyring.backends.Windows import win32cred
        try:rows=win32cred.CredEnumerate(Filter=f'{SERVICE}/smtp/*')
        except Exception as exc:
            if getattr(exc,'winerror',None)==1168:return set()
            raise
        return {r['TargetName'][len(SERVICE)+1:] for r in rows
                if r['TargetName'].startswith(SERVICE+'/') and REFERENCE.fullmatch(r['TargetName'][len(SERVICE)+1:])}
    except Exception:raise CredentialError() from None


def cleanup():
    with LOCK, db.connection() as con:
        active=con.execute('SELECT credential_ref FROM smtp_settings WHERE id=1').fetchone()[0]
        for (ref,) in con.execute('SELECT reference FROM smtp_credential_cleanup').fetchall():
            if ref!=active:
                try:delete_secret(ref)
                except CredentialError:
                    technical('smtp_cleanup_pending');continue
            con.execute('DELETE FROM smtp_credential_cleanup WHERE reference=?',(ref,))


def public():
    config=row()
    legacy=config['mode']=='LEGACY' and not desktop_mode()
    ready=bool(os.getenv('VISIONWARDEN_SMTP_HOST') and os.getenv('VISIONWARDEN_SMTP_USER') and os.getenv('VISIONWARDEN_SMTP_PASSWORD')) if legacy else config['mode']=='SMTP' and bool(config['credential_ref'])
    return dict(mode=config['mode'],host=config['host'],port=config['port'],username=config['username'],
                sender_email=config['sender_email'],password_configured=bool(ready),configured=bool(ready),security='STARTTLS')


def save(payload):
    host=payload.host.strip().lower()
    username=payload.username.strip()
    sender=payload.sender_email.strip()
    if not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?',host) or '..' in host:
        raise ValueError('Servidor SMTP inválido')
    if any(c in username for c in '\r\n\x00') or not username:
        raise ValueError('Usuario SMTP inválido')
    if not re.fullmatch(r'[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+',sender):
        raise ValueError('Remitente inválido')
    if payload.password is not None and any(c in payload.password for c in '\r\n\x00'):
        raise ValueError('Contraseña de aplicación inválida')
    password=payload.password.replace(' ','') if payload.password is not None and host=='smtp.gmail.com' else payload.password
    if password is not None and not password.strip():raise ValueError('Contraseña de aplicación vacía')
    with LOCK:
        current=row();old_ref=current['credential_ref'];new_ref=None
        if payload.password is None:
            if current['mode']!='SMTP' or not old_ref:raise ValueError('Ingresá la contraseña de aplicación')
            if (host,payload.port,username)!=(current['host'],current['port'],current['username']):
                raise ValueError('Al cambiar servidor o cuenta, ingresá su contraseña de aplicación')
        else:
            namespace=old_ref.rsplit('/',1)[0] if old_ref else 'smtp/'+uuid.uuid4().hex
            new_ref=namespace+'/'+uuid.uuid4().hex
            with db.connection() as con:con.execute('INSERT INTO smtp_credential_cleanup VALUES (?)',(new_ref,))
            try:_backend().set_password(f'{SERVICE}/{new_ref}','smtp',password)
            except Exception:
                cleanup();raise CredentialError() from None
        try:
            with db.connection() as con:
                con.execute("UPDATE smtp_settings SET mode='SMTP',host=?,port=?,username=?,sender_email=?,credential_ref=? WHERE id=1",
                            (host,payload.port,username,sender,new_ref or old_ref))
                if new_ref:
                    con.execute('DELETE FROM smtp_credential_cleanup WHERE reference=?',(new_ref,))
                    if old_ref:con.execute('INSERT OR IGNORE INTO smtp_credential_cleanup VALUES (?)',(old_ref,))
        except Exception:
            cleanup();raise
        cleanup()
        return public()


def clear():
    with LOCK, db.connection() as con:
        ref=con.execute('SELECT credential_ref FROM smtp_settings WHERE id=1').fetchone()[0]
        if ref:con.execute('INSERT OR IGNORE INTO smtp_credential_cleanup VALUES (?)',(ref,))
        con.execute("UPDATE smtp_settings SET mode='DISABLED',host='',port=587,username='',sender_email='',credential_ref=NULL WHERE id=1")
    cleanup()
    return public()


def sending_config():
    config=row()
    if config['mode']=='SMTP':
        password=get_secret(config['credential_ref'])
        if not password:raise RuntimeError('Configurá la contraseña de aplicación del remitente')
        return config['host'],config['port'],config['username'],password,config['sender_email']
    if config['mode']=='LEGACY' and not desktop_mode():
        host=os.getenv('VISIONWARDEN_SMTP_HOST','').strip();user=os.getenv('VISIONWARDEN_SMTP_USER','').strip()
        return host,int(os.getenv('VISIONWARDEN_SMTP_PORT','587')),user,os.getenv('VISIONWARDEN_SMTP_PASSWORD',''),os.getenv('VISIONWARDEN_SMTP_FROM',user).strip()
    raise RuntimeError('Configurá una cuenta remitente para habilitar el correo')
