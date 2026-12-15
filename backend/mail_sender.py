"""One-time Google sender setup, SMTP upgrade and per-install reconnection."""
from . import database as db,gmail_oauth,smtp_settings
from .app_paths import desktop_mode
from .camera_service import LOCK

SETUP_KEY='gmail_setup_completed'
_setup_requested=False


def request_setup():
    """Reopen setup for this process only, without touching user data or Google."""
    global _setup_requested
    with LOCK:
        _setup_requested=True


def clear_setup_request():
    """Forget an explicit setup request after completion or operational reset."""
    global _setup_requested
    with LOCK:
        _setup_requested=False


def _completed():
    with db.connection() as con:
        row=con.execute('SELECT value FROM operational_state WHERE key=?',(SETUP_KEY,)).fetchone()
    return bool(row and row[0]=='1')


def public():
    result=gmail_oauth.public()
    if result['status']=='NOT_CONFIGURED':
        previous=smtp_settings.public()
        if previous['configured']:
            result=dict(result,provider='SMTP',configured=True,
                email=previous.get('sender_email') or previous.get('username') or None,
                legacy_sender_available=True)
    result.setdefault('legacy_sender_available',False)
    return result


def setup_status():
    gmail=gmail_oauth.public()
    complete=_completed()
    reconnect=gmail['status']=='RECONNECT_REQUIRED'
    desktop=desktop_mode()
    with LOCK:
        requested=_setup_requested
    required=desktop and (requested or not complete or reconnect)
    previous=smtp_settings.public()
    reason=('MAIL_SETUP_REQUESTED' if requested else 'RECONNECT_REQUIRED' if reconnect else 'SMTP_UPGRADE_REQUIRED'
            if previous['configured'] and not complete else 'INITIAL_SETUP') if required else None
    return dict(desktop=desktop,required=required,completed=complete,
        sender_configured=bool(gmail['configured']),provider=public()['provider'],
        reason=reason,client_configured=gmail['client_configured'])


def on_google_connected():
    # Only a successfully persisted Google authorization retires the old sender.
    # A failed/cancelled authorization leaves the current SMTP account intact.
    smtp_settings.clear()


def complete_setup(payload):
    if payload.skip_email:
        # Never hold the shared camera/store lock while waiting for a send or
        # authorization to finish. Gmail takes its send lock before that lock.
        gmail_oauth.cancel_authorization()
        gmail_oauth.clear(revoke=False)
        smtp_settings.clear()
    with LOCK:
        if not payload.skip_email:
            google=gmail_oauth.public()
            if not google['configured'] or google['status']!='CONNECTED':
                raise ValueError('Conectá la cuenta remitente con Google o elegí continuar sin correo')
        with db.connection() as con:
            con.execute('INSERT OR REPLACE INTO operational_state(key,value) VALUES (?,?)',(SETUP_KEY,'1'))
            con.execute('INSERT OR REPLACE INTO operational_state(key,value) VALUES (?,?)',(smtp_settings.SETUP_KEY,'1'))
        clear_setup_request()
    return setup_status()
